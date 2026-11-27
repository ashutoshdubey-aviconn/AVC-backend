"""LoadData packets written in bulk, same rules as one-by-one (2026-11-27).

With ``MQTT_LOAD_DATA_BATCH_SECONDS`` > 0 the queue-2 listener does not start a task per
LoadData packet; it parks the packet on the ``mqtt.loaddata.batch`` RabbitMQ queue.
``flush_load_data_batch`` (wareApp/tasks.py) runs on that timer in the serial queue-2 worker,
drains the queue and calls :func:`process_load_data_batch`, which

1. parses every packet and finds its site (cached) and aisle group (one query for the batch);
   a packet that cannot be parsed or has no aisle group becomes a dead letter, exactly as in
   ``handler.handle_load_data_message``,
2. writes all RawLoadData rows with one ``bulk_create`` in one transaction,
3. after that commit, per reading in arrival order, the monthly min / max and the per-minute
   roll-up, the same calls as the one-by-one path (so a roll-up always sees every raw row of
   the batch).

Messages are acknowledged only after the commit. If the write fails, every message goes back
to the queue and the next flush takes it again (nothing lost, nothing stored twice). A failure
in step 3 is logged and does not undo the stored rows: the roll-up recomputes its window on the
next minute and the monthly bounds on the next reading.

Origin: Ashu
"""

import json
import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import transaction
from kombu import Exchange, Queue

from wareApp.load_data.handler import CONFIGURATION_ERRORS
from wareApp.load_data.monthly import update_monthly_min_max_load
from wareApp.load_data.parser import LoadReading, parse_load_data_message
from wareApp.load_data.rollups import roll_up_load_data_if_due
from wareApp.mqtt.log_context import home_gateway_id_for
from wareApp.mqtt.services import site_cache as site_config
from wareApp.mqtt.services.failures import record_dead_letter
from wareApp.models import AisleGroup, RawLoadData, Site

logger = logging.getLogger(__name__)

BULK_BATCH_SIZE = 1000
# Packets taken from the queue per flush; the rest wait for the next one.
MAX_PACKETS_PER_FLUSH = 20000

BATCH_QUEUE_NAME = "mqtt.loaddata.batch"
BATCH_QUEUE = Queue(
    BATCH_QUEUE_NAME,
    Exchange(BATCH_QUEUE_NAME, type="direct"),
    routing_key=BATCH_QUEUE_NAME,
    durable=True,
)


def batching_enabled():
    """True when LoadData packets are written in batches (MQTT_LOAD_DATA_BATCH_SECONDS > 0).

    Origin: Ashu
    """
    return getattr(settings, "MQTT_LOAD_DATA_BATCH_SECONDS", 0) > 0


def enqueue(site_id, gateway_id, payload):
    """Park one LoadData packet until the next flush (called by the queue-2 listener).

    Origin: Ashu
    """
    from warehouse.celery import app

    with app.producer_or_acquire() as producer:
        producer.publish(
            {"site_id": site_id, "gateway_id": gateway_id, "payload": payload},
            exchange=BATCH_QUEUE.exchange,
            routing_key=BATCH_QUEUE_NAME,
            declare=[BATCH_QUEUE],
            serializer="json",
            delivery_mode=1 if getattr(settings, "MQTT_TRANSIENT_MESSAGES", True) else 2,
            retry=True,
        )


def flush(limit=MAX_PACKETS_PER_FLUSH):
    """Drain the batch queue, store it, ack after the commit (requeue everything on an error).

    Origin: Ashu
    """
    from queue import Empty

    from warehouse.celery import app

    with app.connection_for_read() as connection:
        queue = connection.SimpleQueue(BATCH_QUEUE)
        try:
            messages = []
            while len(messages) < limit:
                try:
                    messages.append(queue.get(block=False))
                except Empty:
                    break
            if not messages:
                return "LoadData batch: queue empty"
            packets = []
            for message in messages:
                body = message.payload
                if isinstance(body, (bytes, str)):
                    body = json.loads(body)
                packets.append(Packet(int(body["site_id"]), str(body["gateway_id"]), body["payload"]))
            try:
                summary = process_load_data_batch(packets)
            except BaseException:
                for message in messages:
                    message.requeue()
                raise
            for message in messages:
                message.ack()
            return summary
        finally:
            queue.close()


@dataclass
class Packet:
    """One queued LoadData packet: site id, gateway id and raw payload.

    Origin: Ashu
    """
    site_id: int
    gateway_id: str
    payload: str


@dataclass
class _Ready:
    """A packet ready to store: its site, aisle group and parsed reading.

    Origin: Ashu
    """
    packet: Packet
    site: Site
    aisle_group: AisleGroup
    reading: LoadReading


def _dead_letter(packet, error):
    """Keep a packet that cannot be stored, as handler.handle_load_data_message does.

    Origin: Ashu
    """
    logger.warning(
        "LoadData packet failed (dead letter): site=%s home_gateway_id=%s error=%s: %s",
        packet.site_id,
        home_gateway_id_for(packet.site_id, packet.gateway_id),
        type(error).__name__,
        str(error)[:120],
    )
    record_dead_letter(
        "LoadData",
        packet.site_id,
        packet.gateway_id,
        packet.payload,
        error,
        dedupe=isinstance(error, CONFIGURATION_ERRORS),
    )


def _aisle_groups(site_legs):
    """{(site_id, leg): [aisle groups]} for the batch, one query.

    Origin: Ashu
    """
    found = defaultdict(list)
    if not site_legs:
        return found
    site_ids = {site_id for site_id, _ in site_legs}
    legs = {leg for _, leg in site_legs}
    for aisle in AisleGroup.objects.filter(site_id__in=site_ids, attached_leg_id__in=legs):
        found[(aisle.site_id, str(aisle.attached_leg_id))].append(aisle)
    return found


def process_load_data_batch(packets):
    """Store a batch of LoadData packets (see the module docstring); returns a summary line.

    Origin: Ashu
    """
    started = time.monotonic()
    parsed = []
    unknown_sites = 0
    dead_letters = 0
    for packet in packets:
        try:
            site = site_config.site(packet.site_id)
        except Site.DoesNotExist:
            unknown_sites += 1
            logger.warning("Ignoring queued LoadData for missing site %s from gateway %s",
                           packet.site_id, packet.gateway_id)
            continue
        try:
            parsed.append((packet, site, parse_load_data_message(packet.payload)))
        except Exception as error:
            dead_letters += 1
            _dead_letter(packet, error)

    aisles = _aisle_groups({(site.id, str(reading.leg_id)) for _, site, reading in parsed})
    ready = []
    for packet, site, reading in parsed:
        matches = aisles.get((site.id, str(reading.leg_id)), [])
        if len(matches) == 1:
            ready.append(_Ready(packet, site, matches[0], reading))
            continue
        # The same errors AisleGroup.objects.get() raises in the one-by-one path.
        if matches:
            error = MultipleObjectsReturned("get() returned more than one AisleGroup -- it returned "
                                            f"{len(matches)}!")
        else:
            error = AisleGroup.DoesNotExist("AisleGroup matching query does not exist.")
        dead_letters += 1
        _dead_letter(packet, error)

    with transaction.atomic():
        RawLoadData.objects.bulk_create(
            [
                RawLoadData(
                    site=item.site,
                    aisle_group=item.aisle_group,
                    load_data=item.reading.load_value,
                    created=item.reading.created,
                    epoch_time=item.reading.epoch_time,
                )
                for item in ready
            ],
            batch_size=BULK_BATCH_SIZE,
        )
    stored_at = time.monotonic()

    follow_up_failures = 0
    for item in ready:
        try:
            if item.site.is_loadGraph_visible:
                update_monthly_min_max_load(item.site, item.aisle_group, item.reading)
            roll_up_load_data_if_due(
                item.site,
                item.reading.created,
                home_gateway_id=home_gateway_id_for(item.packet.site_id, item.packet.gateway_id),
            )
        except Exception:
            follow_up_failures += 1
            logger.exception(
                "LoadData roll-up / monthly min-max failed after the raw row was stored: "
                "site=%s leg=%s at %s",
                item.site.id,
                item.reading.leg_id,
                item.reading.created,
            )

    finished = time.monotonic()
    sites = Counter(item.site.id for item in ready)
    summary = (
        f"LoadData batch: {len(packets)} packets, {len(ready)} raw rows stored for {len(sites)} sites "
        f"(BULK CREATE {(stored_at - started) * 1000:.0f} ms, roll-ups {(finished - stored_at) * 1000:.0f} ms)"
    )
    if dead_letters or unknown_sites or follow_up_failures:
        summary += (
            f"; dead letters {dead_letters}, unknown sites {unknown_sites}, "
            f"roll-up failures {follow_up_failures}"
        )
    logger.info(summary)
    return summary
