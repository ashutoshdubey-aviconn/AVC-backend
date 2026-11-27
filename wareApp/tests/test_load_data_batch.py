"""LoadData written in bulk (wareApp/load_data/batch.py, 2026-11-27): the same rows and roll-ups
as one task per packet; bad packets become dead letters; nothing is acknowledged before the
commit."""

from unittest import mock

from django.core.cache import cache
from django.db import OperationalError
from django.test import TestCase, override_settings

from wareApp.load_data import batch, handler, rollups
from wareApp.models import (
    AisleGroup,
    DailyLoadData,
    HourlyLoadData,
    MainsDgLoadData,
    MonthlyMinMaxLoadData,
    MqttDeadLetter,
    RawLoadData,
    Site,
    SiteLoadPower,
)


def load_message(leg, minute, second, value):
    return (
        f"b'load_value:{value},leg_id:{leg},meter_number:99,"
        f"date:2026-11-26 {minute // 60:02d}:{minute % 60:02d}:{second:02d}.000000,"
        f"epoch:{1795700000 + minute * 60 + second}'"
    )


def reset_rollup_state():
    rollups._last_rollup_minute_by_site.clear()
    rollups._last_daily_rollup_hour_by_site.clear()
    rollups._rollup_locks_by_site.clear()


def snapshot():
    """Every row the LoadData path writes, without ids and wall-clock times."""
    return {
        "raw": sorted(RawLoadData.objects.values_list("site_id", "aisle_group_id", "load_data", "created", "epoch_time")),
        "hourly": sorted(map(repr, HourlyLoadData.objects.values_list("site_id", "aisle_group_id", "load_data", "created"))),
        "mainsdg": sorted(map(repr, MainsDgLoadData.objects.values_list("site_id", "aisle_group_id", "load_data", "created"))),
        "daily": sorted(map(repr, DailyLoadData.objects.values_list("site_id", "aisle_group_id", "load_data", "created"))),
        "monthly": sorted(MonthlyMinMaxLoadData.objects.values_list("site_id", "supply_source", "min_load", "max_load")),
        "site_load": sorted(SiteLoadPower.objects.values_list("Associated_Site_id", "min_load", "max_load")),
    }


def clear_load_tables():
    for model in (RawLoadData, HourlyLoadData, MainsDgLoadData, DailyLoadData, MonthlyMinMaxLoadData):
        model.objects.all().delete()
    SiteLoadPower.objects.update(min_load=0, max_load=0)


class LoadDataBatchTests(TestCase):
    def setUp(self):
        cache.clear()
        reset_rollup_state()
        self.site = Site.objects.create(site_name="Batch load site", site_type=1, is_loadGraph_visible=True)
        self.aisles = [AisleGroup.objects.create(site=self.site, aisleGroupName=name) for name in ("Mains", "DG", "L1")]
        for aisle in self.aisles:
            aisle.refresh_from_db()
        self.legs = [aisle.attached_leg_id for aisle in self.aisles]

    def packets(self):
        """Three aisles, readings over several minutes and across an hour boundary."""
        out = []
        for minute in (58, 59, 60, 61, 62, 125):
            for second in (5, 35):
                for index, leg in enumerate(self.legs):
                    value = 100 + index * 10 + minute + second / 100
                    out.append(batch.Packet(self.site.id, "gw-1", load_message(leg, 600 + minute, second, value)))
        return out

    def test_same_rows_and_rollups_as_one_by_one(self):
        packets = self.packets()
        for packet in packets:
            handler.handle_load_data_message(None, self.site, packet.site_id, packet.gateway_id, packet.payload, ["LoadData"])
        one_by_one = snapshot()
        self.assertEqual(len(one_by_one["raw"]), len(packets))
        self.assertTrue(one_by_one["hourly"])

        clear_load_tables()
        cache.clear()
        reset_rollup_state()
        summary = batch.process_load_data_batch(packets)

        self.assertEqual(snapshot(), one_by_one)
        self.assertIn(f"{len(packets)} raw rows stored for 1 sites", summary)

    def test_one_insert_statement_for_the_raw_rows(self):
        packets = self.packets()[:9]
        with mock.patch.object(RawLoadData.objects, "bulk_create", wraps=RawLoadData.objects.bulk_create) as bulk:
            batch.process_load_data_batch(packets)
        bulk.assert_called_once()
        self.assertEqual(len(bulk.call_args.args[0]), 9)

    def test_bad_packets_become_dead_letters_and_the_rest_is_stored(self):
        good = batch.Packet(self.site.id, "gw-1", load_message(self.legs[0], 600, 1, 5.0))
        unparsable = batch.Packet(self.site.id, "gw-1", "b'bad-payload'")
        unknown_leg = batch.Packet(self.site.id, "gw-2", load_message("999999", 600, 2, 5.0))
        unknown_site = batch.Packet(987654, "gw-3", load_message(self.legs[0], 600, 3, 5.0))
        summary = batch.process_load_data_batch([good, unparsable, unknown_leg, unknown_site])

        self.assertEqual(RawLoadData.objects.count(), 1)
        errors = sorted(MqttDeadLetter.objects.filter(message_type="LoadData").values_list("error", flat=True))
        self.assertEqual(len(errors), 2)
        self.assertTrue(any(e.startswith("DoesNotExist") for e in errors))
        self.assertIn("dead letters 2, unknown sites 1", summary)

    def test_database_error_stores_nothing_and_raises(self):
        with mock.patch.object(RawLoadData.objects, "bulk_create", side_effect=OperationalError("gone")):
            with self.assertRaises(OperationalError):
                batch.process_load_data_batch(self.packets()[:3])
        self.assertFalse(RawLoadData.objects.exists())
        self.assertFalse(MqttDeadLetter.objects.exists())

    def test_rollup_failure_keeps_the_stored_rows(self):
        with mock.patch.object(batch, "roll_up_load_data_if_due", side_effect=RuntimeError("boom")):
            summary = batch.process_load_data_batch(self.packets()[:3])
        self.assertEqual(RawLoadData.objects.count(), 3)
        self.assertIn("roll-up failures 3", summary)


class _FakeMessage:
    def __init__(self, body, log):
        self.payload = body
        self.log = log

    def ack(self):
        self.log.append("ack")

    def requeue(self):
        self.log.append("requeue")


class _FakeQueue:
    def __init__(self, bodies, log):
        self.messages = [_FakeMessage(b, log) for b in bodies]

    def get(self, block=False):
        from queue import Empty

        if not self.messages:
            raise Empty()
        return self.messages.pop(0)

    def close(self):
        pass


class FlushAndListenerTests(TestCase):
    def setUp(self):
        cache.clear()
        reset_rollup_state()
        self.site = Site.objects.create(site_name="Flush load site", site_type=1)
        self.aisle = AisleGroup.objects.create(site=self.site, aisleGroupName="L1")
        self.aisle.refresh_from_db()
        self.log = []

    def flush(self, bodies):
        connection = mock.MagicMock()
        connection.__enter__.return_value.SimpleQueue.return_value = _FakeQueue(bodies, self.log)
        with mock.patch("warehouse.celery.app.connection_for_read", return_value=connection):
            return batch.flush()

    def body(self, second):
        return {"site_id": self.site.id, "gateway_id": "gw-1",
                "payload": load_message(self.aisle.attached_leg_id, 600, second, 1.0)}

    def test_flush_stores_and_acks_after_commit(self):
        summary = self.flush([self.body(1), self.body(2)])
        self.assertIn("2 raw rows stored", summary)
        self.assertEqual(self.log, ["ack", "ack"])
        self.assertEqual(RawLoadData.objects.count(), 2)

    def test_flush_requeues_everything_on_error(self):
        with mock.patch.object(RawLoadData.objects, "bulk_create", side_effect=OperationalError("gone")):
            with self.assertRaises(OperationalError):
                self.flush([self.body(1), self.body(2)])
        self.assertEqual(self.log, ["requeue", "requeue"])

    def test_empty_queue(self):
        self.assertEqual(self.flush([]), "LoadData batch: queue empty")

    def listener_on_message(self):
        from wareApp.mqtt import consumers

        captured = {}
        with mock.patch.object(consumers, "_run_isolated_mqtt_client",
                               side_effect=lambda *a: captured.setdefault("on_message", a[3])):
            consumers.run_mqtt_client2()
        return captured["on_message"]

    def mqtt_message(self):
        return mock.Mock(topic=f"/Acclivate/iOmniControl/{self.site.id}/gw-1/in/LoadData/current",
                         payload=load_message(self.aisle.attached_leg_id, 600, 1, 1.0).encode())

    @override_settings(MQTT_LOAD_DATA_BATCH_SECONDS=10)
    def test_listener_parks_packets_when_batching(self):
        on_message = self.listener_on_message()
        with mock.patch.object(batch, "enqueue") as enqueue, \
                mock.patch("wareApp.tasks.process_load_data_message.apply_async") as task:
            on_message(None, None, self.mqtt_message())
        enqueue.assert_called_once()
        task.assert_not_called()

    @override_settings(MQTT_LOAD_DATA_BATCH_SECONDS=0)
    def test_listener_starts_a_task_per_packet_when_off(self):
        on_message = self.listener_on_message()
        with mock.patch.object(batch, "enqueue") as enqueue, \
                mock.patch("wareApp.tasks.process_load_data_message.apply_async") as task:
            on_message(None, None, self.mqtt_message())
        task.assert_called_once()
        enqueue.assert_not_called()
