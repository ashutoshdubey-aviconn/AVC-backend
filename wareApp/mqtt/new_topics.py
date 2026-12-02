"""New gateway topics: logged, nothing else (user request 2026-12-02).

The queue 1 / queue 2 listeners subscribe only to the message types they handle
(routing.QUEUE_ONE_SUBSCRIPTIONS / QUEUE_TWO_SUBSCRIPTIONS), so a topic of a new
type was never delivered to the backend and disappeared without a trace. This
watcher is one more Paho client, started inside the queue 1 listener process, that
subscribes to everything under ``/Acclivate/iOmniControl/#`` and writes a log line
for any topic whose type no listener handles (or that does not follow the gateway
topic format). It stores nothing, queues nothing and never raises.

Known types (consumption, FIREALARM, load, SupplyTime, recovery, sync, remoteAccess,
LoadData) are skipped here; their own listener handles or logs them. To stop the
log filling up, a topic kind is logged at once the first time and then at most once
per NEW_TOPIC_LOG_INTERVAL seconds, with how many packets came in between.

clean_session=True and QoS 0: while the listener is down nothing is kept for this
client on the broker (it only logs).
"""

import logging
import threading
import time

from django.conf import settings

from wareApp.mqtt.routing import QUEUE_ONE_MESSAGE_TYPES, QUEUE_TWO_MESSAGE_TYPES
from wareApp.mqtt.topics import TopicParseError, parse_gateway_topic

logger = logging.getLogger(__name__)

NEW_TOPIC_SUBSCRIPTION = "/Acclivate/iOmniControl/#"
KNOWN_MESSAGE_TYPES = QUEUE_ONE_MESSAGE_TYPES | QUEUE_TWO_MESSAGE_TYPES
NEW_TOPIC_LOG_INTERVAL = 600      # seconds between two log lines for the same topic kind
PAYLOAD_LOG_CHARS = 1000          # payload text kept in the log line


def topic_kind(topic):
    """Key of a new topic for the log limit, or None when a listener handles the topic.

    A parsed gateway topic of a new type gives ``type/subtype`` (site and gateway left
    out, so every gateway sending it counts as one kind); a topic that does not follow
    the gateway format gives the topic with site and gateway replaced by ``+``.

    Origin: Ashu
    """
    try:
        parsed = parse_gateway_topic(topic)
    except TopicParseError:
        segments = topic.split("/")
        if len(segments) > 4:
            segments[3] = segments[4] = "+"
        return "unparsed:" + "/".join(segments)
    # The listeners subscribe to ".../in/<type>/#" with the exact type, so the topic's own
    # type segment decides (e.g. "consumption_v2" reaches no listener: it is new).
    raw_type = topic.split("/")[6]
    if raw_type in KNOWN_MESSAGE_TYPES:
        return None
    return f"{raw_type}/{parsed.message_subtype}"


def _payload_text(payload):
    """Payload as text for the log (bytes decoded, cut to PAYLOAD_LOG_CHARS).

    Origin: Ashu
    """
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", errors="replace")
    text = str(payload)
    if len(text) > PAYLOAD_LOG_CHARS:
        text = text[:PAYLOAD_LOG_CHARS] + f"... ({len(text)} chars)"
    return text


class NewTopicLog:
    """Logs new topics, each kind at most once per ``interval`` seconds.

    Origin: Ashu
    """

    def __init__(self, interval=NEW_TOPIC_LOG_INTERVAL, clock=time.monotonic):
        self.interval = interval
        self.clock = clock
        self._last = {}       # kind -> time of its last log line
        self._skipped = {}    # kind -> packets not logged since then
        self._lock = threading.Lock()

    def handle(self, topic, payload):
        """Log ``topic`` / ``payload`` when it is a new topic. Returns True when a line was written.

        Origin: Ashu
        """
        kind = topic_kind(topic)
        if kind is None:
            return False
        now = self.clock()
        with self._lock:
            last = self._last.get(kind)
            if last is not None and now - last < self.interval:
                self._skipped[kind] = self._skipped.get(kind, 0) + 1
                return False
            skipped = self._skipped.pop(kind, 0)
            first = last is None
            self._last[kind] = now
        logger.warning(
            "New MQTT topic (no handler, ignored)%s: topic=%s payload=%s%s",
            " - first time" if first else "",
            topic,
            _payload_text(payload),
            f" (+{skipped} more of this kind since the last line)" if skipped else "",
        )
        return True


def start_new_topic_watcher():
    """Start the watcher client in a background thread; returns the client (or None when off).

    Origin: Ashu
    """
    if not getattr(settings, "MQTT_NEW_TOPIC_WATCHER", True):
        logger.info("New topic watcher is off (MQTT_NEW_TOPIC_WATCHER)")
        return None
    import paho.mqtt.client as mqtt

    log = NewTopicLog()

    def on_connect(client, userdata, flags, rc):
        """Subscribe to every gateway topic on (re)connect.

        Origin: Ashu
        """
        if rc:
            logger.error("New topic watcher: MQTT connection rejected: rc=%s", rc)
            return
        client.subscribe(NEW_TOPIC_SUBSCRIPTION, qos=0)
        logger.info("New topic watcher connected (%s)", NEW_TOPIC_SUBSCRIPTION)

    def on_message(client, userdata, msg):
        """Log a new topic; never raises (it must not stop the client's thread).

        Origin: Ashu
        """
        try:
            log.handle(msg.topic, msg.payload)
        except Exception:
            logger.exception("New topic watcher failed on topic %r", getattr(msg, "topic", None))

    client = mqtt.Client(
        getattr(settings, "MQTT_NEW_TOPIC_CLIENT_ID", "server_paho_new_topics"), clean_session=True
    )
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(
        getattr(settings, "MQTT_BROKER_HOST", "127.0.0.1"),
        getattr(settings, "MQTT_BROKER_PORT", 1883),
        60,
    )
    client.loop_start()
    return client
