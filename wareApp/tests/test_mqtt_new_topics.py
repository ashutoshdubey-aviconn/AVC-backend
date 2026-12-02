"""New gateway topics are only logged, never stored or queued, and never crash (2026-12-02)."""

import logging
from unittest import mock

from django.test import SimpleTestCase, override_settings

from wareApp.mqtt import new_topics
from wareApp.mqtt.new_topics import NewTopicLog, topic_kind

GW = "/Acclivate/iOmniControl/185/avc_FM_gw_000185_1/in"


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class TopicKindTests(SimpleTestCase):
    def test_known_types_are_skipped(self):
        for kind in ("consumption", "FIREALARM", "load", "SupplyTime", "LoadData", "sync", "remoteAccess"):
            self.assertIsNone(topic_kind(f"{GW}/{kind}/state"), kind)
        self.assertIsNone(topic_kind(f"{GW}/recovery/hourlyConsumption"))
        self.assertIsNone(topic_kind(f"{GW}/recovery/someNewRecovery"))   # queue 1 logs this one

    def test_new_types(self):
        self.assertEqual(topic_kind(f"{GW}/temperature/state"), "temperature/state")
        # The listeners subscribe to the exact type: "consumption_v2" reaches none of them.
        self.assertEqual(topic_kind(f"{GW}/consumption_v2/state"), "consumption_v2/state")
        # Same kind for every site and gateway.
        self.assertEqual(topic_kind("/Acclivate/iOmniControl/29/avc_x_1/in/temperature/state"), "temperature/state")

    def test_topics_outside_the_gateway_format(self):
        self.assertEqual(topic_kind("/Acclivate/iOmniControl/185/gw1/out/config/x"),
                         "unparsed:/Acclivate/iOmniControl/+/+/out/config/x")
        self.assertEqual(topic_kind("/Acclivate/iOmniControl/abc"), "unparsed:/Acclivate/iOmniControl/abc")


class NewTopicLogTests(SimpleTestCase):
    def test_logs_topic_and_payload_then_limits(self):
        clock = FakeClock()
        log = NewTopicLog(interval=600, clock=clock)
        with self.assertLogs("wareApp.mqtt.new_topics", level=logging.WARNING) as logs:
            self.assertTrue(log.handle(f"{GW}/temperature/state", b'{"temp": 61.5}'))
            self.assertFalse(log.handle(f"{GW}/temperature/state", b"x"))
            self.assertFalse(log.handle(f"{GW}/temperature/state", b"y"))
            clock.now = 601
            self.assertTrue(log.handle(f"{GW}/temperature/state", b'{"temp": 62}'))
        self.assertIn("first time", logs.output[0])
        self.assertIn(f"topic={GW}/temperature/state", logs.output[0])
        self.assertIn('payload={"temp": 61.5}', logs.output[0])
        self.assertIn("+2 more of this kind", logs.output[1])
        self.assertEqual(len(logs.output), 2)

    def test_known_topic_writes_nothing(self):
        with self.assertNoLogs("wareApp.mqtt.new_topics", level=logging.WARNING):
            self.assertFalse(NewTopicLog().handle(f"{GW}/consumption/state", b"anything"))

    def test_odd_payloads_do_not_crash(self):
        log = NewTopicLog(interval=0)
        with self.assertLogs("wareApp.mqtt.new_topics", level=logging.WARNING) as logs:
            log.handle(f"{GW}/a/b", b"\xff\xfe binary")
            log.handle(f"{GW}/c/d", b"x" * 5000)
            log.handle(f"{GW}/e/f", "")
        self.assertIn("(5000 chars)", logs.output[1])


class WatcherClientTests(SimpleTestCase):
    @override_settings(MQTT_NEW_TOPIC_WATCHER=False)
    def test_off_by_setting(self):
        self.assertIsNone(new_topics.start_new_topic_watcher())

    @override_settings(MQTT_NEW_TOPIC_WATCHER=True, MQTT_NEW_TOPIC_CLIENT_ID="watch-test")
    def test_client_subscribes_to_everything_and_survives_errors(self):
        with mock.patch("paho.mqtt.client.Client") as client_cls:
            client = new_topics.start_new_topic_watcher()
        client_cls.assert_called_once_with("watch-test", clean_session=True)
        client.loop_start.assert_called_once()
        client.on_connect(client, None, {}, 0)
        client.subscribe.assert_called_once_with("/Acclivate/iOmniControl/#", qos=0)
        bad = mock.Mock(topic=None, payload=b"x")   # a broken message: logged, no exception
        with self.assertLogs("wareApp.mqtt.new_topics", level=logging.ERROR):
            client.on_message(client, None, bad)
