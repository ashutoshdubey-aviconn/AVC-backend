"""Lights per aisle -> max possible units, the Above Max Possible alarm and aisleLights/ (2026-12-02)."""

from datetime import date
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from wareApp import light_capacity
from wareApp.models import (
    AisleGroup, AisleLight, AlarmNotifications, AlarmSetting, DailySiteReading, Site, SiteBaseline, User,
)
from wareApp.mqtt.services.consumption_alarms import evaluate_daily_alarms

DAY = date(2026, 12, 1)
URL = "/api/aisleLights/"


class LightsMixin:
    def setUp(self):
        cache.clear()
        self.site = Site.objects.create(site_name="Lights site", site_type=2, nl_operation_hours=12, is_live=True)
        self.nl = self.make_aisle("F1-A-Block")
        self.el = self.make_aisle("F1-A-EL")

    def make_aisle(self, name, site=None):
        site = site or self.site
        aisle = AisleGroup.objects.create(site=site, aisleGroupName=name, is_active=True)
        aisle.refresh_from_db()
        SiteBaseline.objects.create(
            associated_site_id=site, leg_id=aisle.attached_leg_id, baseline_value=500.0,
            working_hours=10, baseline_from=date(2026, 1, 1),
        )
        return aisle

    def lights(self, aisle, *groups):
        for label, watt, count in groups:
            AisleLight.objects.create(aisle=aisle, label=label, watt=watt, count=count)


class CapacityTests(LightsMixin, TestCase):
    def test_mixed_watts_nl_hours_and_buffer(self):
        # 40 x 20 W + 10 x 200 W = 2.8 kW; NL 12 h -> 33.6 kWh; +20 % -> 40.32 kWh / day, 3.36 kWh / h
        self.lights(self.nl, ("Tube", 20, 40), ("Highbay", 200, 10))
        cap = light_capacity.capacity(self.nl)
        self.assertEqual((cap.supply, cap.hours, cap.lights, cap.buffer_percent), ("NL", 12.0, 50, 20.0))
        self.assertAlmostEqual(cap.connected_kw, 2.8)
        self.assertAlmostEqual(cap.expected_daily_kwh, 33.6)
        self.assertAlmostEqual(cap.max_daily_kwh, 40.32)
        self.assertAlmostEqual(cap.max_hourly_kwh, 3.36)

    def test_el_runs_24_hours(self):
        self.lights(self.el, ("", 40, 10))   # 0.4 kW x 24 h = 9.6 -> 11.52
        cap = light_capacity.capacity(self.el)
        self.assertEqual((cap.supply, cap.hours), ("EL", 24.0))
        self.assertAlmostEqual(cap.max_daily_kwh, 11.52)

    def test_nl_without_site_hours_uses_baseline_hours(self):
        Site.objects.filter(pk=self.site.pk).update(nl_operation_hours=None, light_buffer_percent=0)
        site = Site.objects.get(pk=self.site.pk)
        self.lights(self.nl, ("", 100, 10))   # 1 kW x 10 h (baseline working hours), no buffer
        cap = light_capacity.capacity(self.nl, site=site)
        self.assertEqual(cap.hours, 10.0)
        self.assertAlmostEqual(cap.max_daily_kwh, 10.0)

    def test_no_lights_no_limit(self):
        cap = light_capacity.capacity(self.nl)
        self.assertEqual((cap.lights, cap.expected_daily_kwh, cap.max_daily_kwh, cap.max_hourly_kwh),
                         (0, None, None, None))

    def test_big_aisle_of_12000_units_a_day(self):
        # The future case asked about: a big saving aisle that really uses ~12,000 kWh a day.
        self.lights(self.nl, ("Highbay", 200, 5000))   # 1,000 kW x 12 h = 12,000 kWh
        self.assertAlmostEqual(light_capacity.capacity(self.nl).expected_daily_kwh, 12000.0)


@patch("wareApp.mqtt.services.consumption_alarms.notify")
class AboveMaxAlarmTests(LightsMixin, TestCase):
    def reading(self, aisle, kwh, day=DAY):
        return DailySiteReading.objects.create(
            associated_Site=self.site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
            unit_consumption=kwh, reading_for=day, is_visible=True,
        )

    def above_max(self):
        return AlarmNotifications.objects.filter(Alarm_type=AlarmNotifications.ABOVE_MAX_POSSIBLE)

    def test_raised_above_max_and_value_kept(self, notify):
        self.lights(self.nl, ("Tube", 20, 40), ("Highbay", 200, 10))   # max 40.32 kWh
        self.assertNotIn("Above Max Possible Consumption", evaluate_daily_alarms(self.site, self.nl, self.reading(self.nl, 40.0)))
        stored = evaluate_daily_alarms(self.site, self.nl, self.reading(self.nl, 45.0, day=date(2026, 12, 2)))
        self.assertIn("Above Max Possible Consumption", stored)
        alarm = self.above_max().get()
        self.assertEqual((alarm.Alarm_priority, alarm.notified_value), (AlarmNotifications.PRIORITY_HIGH, 45.0))
        self.assertIn("max=40.32", alarm.to_do)
        self.assertEqual(DailySiteReading.objects.get(reading_for=date(2026, 12, 2)).unit_consumption, 45.0)
        notify.assert_called()

    def test_once_per_aisle_and_day(self, notify):
        self.lights(self.nl, ("", 100, 1))
        reading = self.reading(self.nl, 50.0)
        evaluate_daily_alarms(self.site, self.nl, reading)
        evaluate_daily_alarms(self.site, self.nl, reading)
        self.assertEqual(self.above_max().count(), 1)

    def test_not_raised_without_lights_or_when_off(self, notify):
        evaluate_daily_alarms(self.site, self.nl, self.reading(self.nl, 9999.0))
        self.assertFalse(self.above_max().exists())
        self.lights(self.el, ("", 10, 1))
        AlarmSetting.objects.create(site=self.site, alarm_type=AlarmNotifications.ABOVE_MAX_POSSIBLE,
                                    mode=AlarmSetting.OFF)
        cache.clear()
        evaluate_daily_alarms(self.site, self.el, self.reading(self.el, 9999.0))
        self.assertFalse(self.above_max().exists())

    def test_needs_no_baseline(self, notify):
        SiteBaseline.objects.all().delete()
        cache.clear()
        self.lights(self.el, ("", 10, 1))   # 0.24 -> 0.288 kWh
        self.assertEqual(evaluate_daily_alarms(self.site, self.el, self.reading(self.el, 1.0)),
                         ["Above Max Possible Consumption"])


class AisleLightsApiTests(LightsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create(username="admin", UserType=1))

    def rows(self, body):
        return {row["aisle_name"]: row for row in body["aisles"]}

    def test_save_groups_and_read_limits(self):
        body = self.client.post(URL, {"site_id": self.site.id, "aisle_id": self.nl.id, "groups": [
            {"label": "Tube", "watt": 20, "count": 40}, {"label": "Highbay", "watt": "200", "count": 10},
        ]}, format="json").json()
        self.assertEqual(body["msg"], "Lights saved for F1-A-Block.")
        nl = self.rows(body)["F1-A-Block"]
        self.assertEqual([(g["label"], g["watt"], g["count"]) for g in nl["groups"]],
                         [("Tube", 20, 40), ("Highbay", 200, 10)])
        self.assertEqual((nl["supply"], nl["hours"], nl["lights"], nl["connected_kw"]), ("NL", 12.0, 50, 2.8))
        self.assertEqual((nl["expected_daily_kwh"], nl["max_daily_kwh"], nl["max_hourly_kwh"]), (33.6, 40.32, 3.36))
        self.assertIsNone(self.rows(body)["F1-A-EL"]["max_daily_kwh"])
        self.assertEqual(body["totals"], {"lights": 50, "connected_kw": 2.8, "expected_daily_kwh": 33.6,
                                          "max_daily_kwh": 40.32})
        # Saving again replaces the groups; [] removes them.
        self.client.post(URL, {"site_id": self.site.id, "aisle_id": self.nl.id,
                               "groups": [{"watt": 40, "count": 5}]}, format="json")
        self.assertEqual(list(AisleLight.objects.values_list("watt", "count")), [(40, 5)])
        self.client.post(URL, {"site_id": self.site.id, "aisle_id": self.nl.id, "groups": []}, format="json")
        self.assertFalse(AisleLight.objects.exists())

    def test_buffer_percent(self):
        self.lights(self.nl, ("", 100, 10))   # 1 kW x 12 h
        body = self.client.post(URL, {"site_id": self.site.id, "buffer_percent": 50}, format="json").json()
        self.assertEqual((body["buffer_percent"], self.rows(body)["F1-A-Block"]["max_daily_kwh"]), (50.0, 18.0))
        self.assertEqual(Site.objects.get(pk=self.site.pk).light_buffer_percent, 50)

    def test_invalid_requests(self):
        other = Site.objects.create(site_name="Other", site_type=2)
        foreign = self.make_aisle("X", site=other)
        cases = [
            ({"site_id": 999999, "buffer_percent": 10}, "valid site_id"),
            ({"site_id": self.site.id}, "aisle_id with groups"),
            ({"site_id": self.site.id, "buffer_percent": -1}, "buffer_percent"),
            ({"site_id": self.site.id, "aisle_id": foreign.id, "groups": []}, "not an aisle of this site"),
            ({"site_id": self.site.id, "aisle_id": self.nl.id, "groups": [{"watt": 0, "count": 1}]}, "watt"),
            ({"site_id": self.site.id, "aisle_id": self.nl.id, "groups": [{"watt": 20.5, "count": 1}]}, "whole number"),
            ({"site_id": self.site.id, "aisle_id": self.nl.id, "groups": [{"watt": 20, "count": "x"}]}, "count"),
            ({"site_id": self.site.id, "aisle_id": self.nl.id, "groups": "20W"}, "list"),
        ]
        for payload, text in cases:
            response = self.client.post(URL, payload, format="json")
            self.assertEqual(response.status_code, 400, payload)
            self.assertIn(text, response.json()["msg"], payload)
        self.assertFalse(AisleLight.objects.exists())

    def test_super_admin_only(self):
        client = APIClient()
        client.force_authenticate(User.objects.create(username="customer", UserType=4))
        self.assertEqual(client.get(URL, {"site_id": self.site.id}).status_code, 403)
        self.assertEqual(APIClient().get(URL, {"site_id": self.site.id}).status_code, 401)

    def test_merged_site_shows_its_aisles(self):
        display = Site.objects.create(site_name="Display", site_type=2)
        AisleGroup.objects.filter(pk=self.nl.pk).update(virtual_siteID=display)
        body = self.client.get(URL, {"site_id": display.id}).json()
        self.assertEqual([r["aisle_name"] for r in body["aisles"]], ["F1-A-Block"])
        self.assertEqual(body["aisles"][0]["data_site_id"], self.site.id)


class OldLightFieldsMigrationTests(TestCase):
    def test_copies_total_lights_and_watt(self):
        from importlib import import_module

        from django.apps import apps

        site = Site.objects.create(site_name="Old", site_type=2)
        old = AisleGroup.objects.create(site=site, aisleGroupName="A", total_lights=30, one_light_watt=36)
        AisleGroup.objects.create(site=site, aisleGroupName="B", total_lights=0, one_light_watt=36)
        import_module("wareApp.migrations.0122_aisle_lights").copy_old_light_fields(apps, None)
        self.assertEqual(list(AisleLight.objects.values_list("aisle_id", "watt", "count", "label")),
                         [(old.id, 36, 30, "From aisle setup")])
