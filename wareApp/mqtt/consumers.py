import logging

import paho.mqtt.client as mqtt
from django.conf import settings

from wareApp.mqtt.registry import is_handled
from wareApp.mqtt.routing import (
    QUEUE_ONE_MESSAGE_TYPES,
    QUEUE_ONE_SUBSCRIPTIONS,
    QUEUE_TWO_SUBSCRIPTIONS,
    processing_queue_for_site,
    subscribe,
)
from wareApp.mqtt.envelope import MqttEnvelope
from wareApp.mqtt.services import gateway_activity
from wareApp.mqtt.topics import TopicParseError

logger = logging.getLogger(__name__)


def _publish_options(queue):
    """apply_async options for an MQTT packet task.

    With MQTT_TRANSIENT_MESSAGES (default) packets are published with
    delivery_mode=1: RabbitMQ keeps them in memory instead of writing every
    packet to disk. Packets still queued when RabbitMQ itself restarts are
    lost; missed hours are re-requested by recovery. Alarm e-mails
    (notifications queue) stay persistent.

    Origin: Ashu
    """
    options = {"queue": queue}
    if getattr(settings, "MQTT_TRANSIENT_MESSAGES", True):
        options["delivery_mode"] = 1
    return options


def _queue_one_message_for_processing(site_id, gateway_id, message, topic):
    """``topic`` is anything with ``message_type`` / ``message_subtype`` (an envelope).

    Origin: Ashu
    """
    if not is_handled(topic.message_type, topic.message_subtype):
        logger.info(
            "Ignoring queue1 message without a processing handler: type=%s subtype=%s "
            "site=%s gateway=%s",
            topic.message_type,
            topic.message_subtype,
            site_id,
            gateway_id,
        )
        return False

    from wareApp import tasks
    from wareApp.mqtt import consumption_batch

    if topic.message_type == "consumption" and consumption_batch.batching_enabled():
        consumption_batch.enqueue(site_id, gateway_id, message)
        return True

    tasks.process_mqtt_message.apply_async(
        args=(topic.message_type, topic.message_subtype, site_id, gateway_id, message),
        **_publish_options(processing_queue_for_site(site_id)),
    )
    logger.debug(
        "Queued %s%s for site %s from gateway %s",
        topic.message_type,
        f"/{topic.message_subtype}" if topic.message_type == "recovery" else "",
        site_id,
        gateway_id,
    )
    return True


def _run_isolated_mqtt_client(client_id, subscriptions, description, on_message):
    """Runs one MQTT client with its own client id and subscriptions (clean_session=False) until it
    stops; calls on_message for each packet.

    Origin: Ashu
    """
    def on_connect(client, userdata, flags, rc):
        """On (re)connect: subscribes again, or logs when the broker refused the connection.

        Origin: Ashu
        """
        if rc:
            logger.error("%s MQTT connection rejected: rc=%s", description, rc)
            return

        subscribe(client, subscriptions)
        logger.info("%s MQTT connected", description)

    # clean_session=False: the broker keeps this listener's subscriptions and
    # queues its messages while it is disconnected (restart, deploy, crash).
    client = mqtt.Client(client_id, clean_session=False)
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(
        getattr(settings, "MQTT_BROKER_HOST", "127.0.0.1"),
        getattr(settings, "MQTT_BROKER_PORT", 1883),
        60,
    )
    logger.info("%s MQTT client started", description)
    try:
        from wareApp.mqtt.services import gateway_health

        # Gateway alarms count silence from here at the earliest.
        gateway_health.mark(gateway_health.LISTENER_STARTED_MARKER)
    except Exception:
        logger.exception("Could not record the listener start for gateway health")
    return client.loop_forever(retry_first_connection=True)


def run_mqtt_client1():
    """Run the isolated queue1 MQTT consumer.

    Origin: Ashu
    """

    def on_message(client, userdata, msg):
        """Queue 1 listener: parses the topic, notes gateway activity and hands the packet to the
        consumption batch or the processing queue.

        Origin: Ashu
        """
        try:
            envelope = MqttEnvelope.from_mqtt(msg.topic, msg.payload)
            if envelope.message_type not in QUEUE_ONE_MESSAGE_TYPES:
                logger.warning("Ignoring unexpected queue1 topic: %s", msg.topic)
                return
            gateway_activity.seen(envelope.site_id, envelope.gateway_id, envelope.message_type)

            _queue_one_message_for_processing(
                envelope.site_id, envelope.gateway_id, envelope.payload, envelope
            )
        except TopicParseError as error:
            logger.warning("Ignoring malformed queue1 topic %r: %s", msg.topic, error)
        except Exception:
            logger.exception("Failed to queue queue1 message from topic %s", msg.topic)

    # New topics (types no listener handles) are only logged (2026-12-02, see new_topics.py).
    try:
        from wareApp.mqtt.new_topics import start_new_topic_watcher

        start_new_topic_watcher()
    except Exception:
        logger.exception("Could not start the new topic watcher")

    return _run_isolated_mqtt_client(
        getattr(settings, "MQTT_QUEUE1_CLIENT_ID", "server_paho_client_1"),
        QUEUE_ONE_SUBSCRIPTIONS,
        "Queue1",
        on_message,
    )


def run_mqtt_client2():
    """Run the isolated LoadData MQTT consumer for queue2.

    Origin: Ashu
    """

    def on_message(client, userdata, msg):
        """Queue 2 listener: accepts only LoadData packets and hands them to the queue 2 processing
        task.

        Origin: Ashu
        """
        envelope = None
        try:
            envelope = MqttEnvelope.from_mqtt(msg.topic, msg.payload)
            if envelope.message_type != "LoadData":
                logger.warning("Ignoring unexpected queue2 topic: %s", msg.topic)
                return
            gateway_activity.seen(envelope.site_id, envelope.gateway_id, envelope.message_type)

            from wareApp import tasks
            from wareApp.load_data import batch as load_data_batch

            if load_data_batch.batching_enabled():
                # Written in bulk by flush_load_data_batch (2026-11-27).
                load_data_batch.enqueue(envelope.site_id, envelope.gateway_id, envelope.payload)
                return

            tasks.process_load_data_message.apply_async(
                args=envelope.task_args,
                **_publish_options("queue2_processing"),
            )
            logger.debug(
                "Queued LoadData for site %s from gateway %s",
                envelope.site_id,
                envelope.gateway_id,
            )
        except TopicParseError as error:
            logger.warning("Ignoring malformed LoadData topic %r: %s", msg.topic, error)
        except Exception:
            logger.exception(
                "Failed to queue LoadData for site %s from gateway %s",
                envelope.site_id if envelope else "unknown",
                envelope.gateway_id if envelope else "unknown",
            )

    return _run_isolated_mqtt_client(
        getattr(settings, "MQTT_QUEUE2_CLIENT_ID", "server_paho_client_2"),
        QUEUE_TWO_SUBSCRIPTIONS,
        "Queue2 LoadData",
        on_message,
    )
