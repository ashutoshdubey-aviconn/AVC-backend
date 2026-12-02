"""Aisle count, alarm limits after going live, the light buffer, alarmLimits/ and the automatic
baseline's site settings (decided 2026-12-02; High limit rule changed 2026-12-03:
normal + gap % of (baseline - normal))."""

from datetime import date, timedelta
from importlib import import_module
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from wareApp import aisle_limits, baseline_setup
from wareApp.models import (
    AisleGroup, AisleLight, AlarmNotifications, DailySiteReading, HourlySiteReading, Site, SiteBaseline, User,
)
from wareApp.mqtt.services.consumption_alarms import evaluate_daily_alarms

LIVE = date(2026, 11, 1)
TODAY = date(2026, 11, 10)   # 1-7 Nov complete


class Data(TestCase):
    def setUp(self):
        cache.clear()
        self.site = Site.objects.create(site_name="Limits site", site_type=2, is_live=True)
        self.a = self.aisle("HB-LDB1", 200.0)
        self.b = self.aisle("HB-LDB2", 70.0)

    def aisle(self, name, baseline, site=None):
        site = site or self.site
        aisle = AisleGroup.objects.create(site=site, aisleGroupName=name, is_active=True)
        aisle.refresh_from_db()
        SiteBaseline.objects.create(associated_site_id=site, leg_id=aisle.attached_leg_id,
                                    baseline_value=baseline, working_hours=24, baseline_from=LIVE)
        return aisle

    def days(self, aisle, values, start=LIVE):
        for i, kwh in enumerate(values):
            DailySiteReading.objects.create(
                associated_Site=aisle.site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                unit_consumption=kwh, reading_for=start + timedelta(days=i), daily_baseline_value=0, energy_saved=0,
            )

    def reload(self, obj):
        obj.refresh_from_db()
        return obj


class AisleCountTests(Data):
    def test_count_follows_aisles(self):
        self.assertEqual(self.reload(self.site).total_no_of_aisles, 2)
        other = Site.objects.create(site_name="Display", site_type=2)
        self.b.virtual_siteID = other   # moved under another (display) site
        self.b.save()
        self.assertEqual((self.reload(self.site).total_no_of_aisles, self.reload(other).total_no_of_aisles), (1, 1))
        self.b.delete()
        self.assertEqual(self.reload(other).total_no_of_aisles, 0)

    def test_migration_counts_every_site(self):
        Site.objects.filter(pk=self.site.pk).update(total_no_of_aisles=99)
        import_module("wareApp.migrations.0123_aisle_alarm_limits").count_aisles(apps, None)
        self.assertEqual(self.reload(self.site).total_no_of_aisles, 2)


class StoreLimitsTests(Data):
    def test_waits_until_the_first_days_are_complete_then_normal_plus_half_the_saving(self):
        self.days(self.a, [100, 110, 90, 100, 105, 95, 100])   # avg 100, baseline 200 -> 100 + 50 % x 100
        summary = aisle_limits.store_for_site(self.site, today=date(2026, 11, 7))   # 7 Nov not complete
        self.assertEqual(summary["stored"], [])
        self.assertIn("HB-LDB1", summary["waiting"])
        aisle_limits.store_for_site(self.site, today=TODAY)
        a = self.reload(self.a)
        self.assertEqual((a.normal_daily_kwh, a.high_consumption_units, a.limits_from, a.limits_to, a.limits_baseline),
                         (100.0, 150.0, LIVE, date(2026, 11, 7), 200.0))
        self.assertIsNone(self.reload(self.b).high_consumption_units)   # no readings: waits

    def test_typed_limit_is_kept_and_new_baseline_recalculates(self):
        self.days(self.a, [100] * 7)
        AisleGroup.objects.filter(pk=self.b.pk).update(limits_manual=True, high_consumption_units=55)
        self.days(self.b, [40] * 7)
        aisle_limits.store_for_site(self.site, today=TODAY)
        self.assertEqual(self.reload(self.b).high_consumption_units, 55)
        # A new baseline from 1 Dec: the old limit is cleared (old 75 % rule meanwhile), then worked
        # out again from 1-7 Dec.
        SiteBaseline.objects.filter(leg_id=self.a.attached_leg_id).update(baseline_to=date(2026, 11, 30))
        SiteBaseline.objects.create(associated_site_id=self.site, leg_id=self.a.attached_leg_id,
                                    baseline_value=180.0, working_hours=24, baseline_from=date(2026, 12, 1))
        cache.clear()
        summary = aisle_limits.store_for_site(self.site, today=date(2026, 12, 3))
        self.assertEqual(summary["cleared"], ["HB-LDB1"])
        self.assertIsNone(self.reload(self.a).high_consumption_units)
        self.days(self.a, [80] * 7, start=date(2026, 12, 1))
        aisle_limits.store_for_site(self.site, today=date(2026, 12, 9))
        a = self.reload(self.a)
        self.assertEqual((a.high_consumption_units, a.limits_from), (130.0, date(2026, 12, 1)))   # 80 + 50 % x 100
        self.assertEqual(self.reload(self.b).high_consumption_units, 55)

    def test_old_baseline_uses_the_last_7_days_and_again_every_week(self):
        today = LIVE + timedelta(days=60)   # baseline 60 days old
        self.days(self.a, [999] * 3 + [60] * 7, start=today - timedelta(days=10))   # last 7: 60 each
        aisle_limits.store_for_site(self.site, today=today)
        a = self.reload(self.a)
        self.assertEqual((a.normal_daily_kwh, a.high_consumption_units, a.limits_to), (60.0, 130.0, today - timedelta(days=1)))
        # User's example: baseline 100, normal 30 -> 65.
        SiteBaseline.objects.filter(leg_id=self.a.attached_leg_id).update(baseline_value=100.0)
        cache.clear()
        DailySiteReading.objects.filter(leg_id=self.a.attached_leg_id).update(unit_consumption=30)
        aisle_limits.store_for_site(self.site, today=today + timedelta(days=1))   # new baseline value: at once
        self.assertEqual(self.reload(self.a).high_consumption_units, 65.0)
        self.days(self.a, [40] * 3, start=today)
        aisle_limits.store_for_site(self.site, today=today + timedelta(days=3))   # within the week: kept
        self.assertEqual(self.reload(self.a).high_consumption_units, 65.0)
        self.days(self.a, [40] * 6, start=today + timedelta(days=3))
        aisle_limits.store_for_site(self.site, today=today + timedelta(days=9))   # a week later: 40 -> 70
        self.assertEqual(self.reload(self.a).high_consumption_units, 70.0)

    def test_zero_days_are_skipped(self):
        # New baseline: 3 Nov is 0 (gateway off), so 1-8 Nov without 3 Nov is averaged.
        self.days(self.a, [100, 100, 0, 100, 100, 100, 100, 100])
        aisle_limits.store_for_site(self.site, today=date(2026, 11, 9))
        a = self.reload(self.a)
        self.assertEqual((a.normal_daily_kwh, a.limits_from, a.limits_to), (100.0, LIVE, date(2026, 11, 8)))
        # Not enough days with use yet: waits (old rule meanwhile).
        self.days(self.b, [40, 0, 0, 40, 40, 40, 40, 0])
        aisle_limits.store_for_site(self.site, today=date(2026, 11, 9))
        self.assertIsNone(self.reload(self.b).high_consumption_units)

    def test_old_baseline_skips_zero_days_and_needs_at_least_5(self):
        today = LIVE + timedelta(days=60)
        start = today - timedelta(days=8)
        self.days(self.a, [50, 50, 0, 0, 50, 50, 50, 0], start=start)   # 5 days with use
        aisle_limits.store_for_site(self.site, today=today)
        a = self.reload(self.a)
        self.assertEqual((a.normal_daily_kwh, a.limits_from), (50.0, start))   # 50 + 50 % x 150 = 125
        self.assertEqual(a.high_consumption_units, 125.0)
        self.days(self.b, [30, 0, 30, 30, 0, 30], start=start)   # only 4 days with use
        aisle_limits.store_for_site(self.site, today=today)
        self.assertIsNone(self.reload(self.b).high_consumption_units)
        # A limit worked out earlier is cleared when there are no longer 5 days with use.
        DailySiteReading.objects.filter(leg_id=self.a.attached_leg_id, unit_consumption=50, reading_for__lt=start + timedelta(days=5)).update(unit_consumption=0)
        aisle_limits.store_for_site(self.site, today=today, force=True)
        self.assertIsNone(self.reload(self.a).high_consumption_units)

    def test_no_saving_gives_the_baseline(self):
        self.assertEqual(aisle_limits.high_limit(120, 100, 50), 100)
        self.assertEqual(aisle_limits.high_limit(30, 100, 50), 65)
        self.assertEqual(aisle_limits.high_limit(30, 100, 0), 30)

    def test_site_settings_days_and_percent(self):
        Site.objects.filter(pk=self.site.pk).update(limits_sample_days=5, high_consumption_gap_percent=25)
        self.days(self.a, [100, 100, 100, 100, 100, 999, 999])   # only 1-5 Nov count
        aisle_limits.store_for_site(Site.objects.get(pk=self.site.pk), today=date(2026, 11, 6))
        self.assertEqual(self.reload(self.a).high_consumption_units, 125.0)   # 100 + 25 % x 100

    def test_light_buffer_just_enough_plus_10_unless_typed(self):
        AisleLight.objects.create(aisle=self.a, watt=100, count=50)   # 5 kW x 24 h = 120 kWh
        self.days(self.a, [100, 130, 110, 100, 100, 100, 100])        # 130 needs 8.4 % -> 9 + 10 = 19 -> min 20
        aisle_limits.store_for_site(self.site, today=TODAY)
        self.assertEqual(self.reload(self.site).light_buffer_percent, 20)
        DailySiteReading.objects.filter(leg_id=self.a.attached_leg_id, reading_for=LIVE).update(unit_consumption=150)
        aisle_limits.store_for_site(self.site, today=TODAY, force=True)   # 150 needs 25 % -> 35
        self.assertEqual(self.reload(self.site).light_buffer_percent, 35)
        Site.objects.filter(pk=self.site.pk).update(light_buffer_percent=12, light_buffer_manual=True)
        aisle_limits.store_for_site(Site.objects.get(pk=self.site.pk), today=TODAY, force=True)
        self.assertEqual(self.reload(self.site).light_buffer_percent, 12)

    def test_daily_job_runs_live_sites(self):
        self.days(self.a, [100] * 7)
        with mock.patch.object(aisle_limits, "date") as fake:
            fake.today.return_value = TODAY
            self.assertEqual(aisle_limits.store_all(), 1)


@mock.patch("wareApp.mqtt.services.consumption_alarms.notify")
class HighConsumptionUsesAisleLimitTests(Data):
    def test_aisle_limit_first(self, notify):
        AisleGroup.objects.filter(pk=self.a.pk).update(high_consumption_units=150.0)
        a = self.reload(self.a)
        day = date(2026, 11, 20)
        for kwh, d in ((149.0, day), (151.0, day + timedelta(days=1))):
            reading = DailySiteReading.objects.create(
                associated_Site=self.site, aisle_group=a, leg_id=a.attached_leg_id, unit_consumption=kwh,
                reading_for=d, is_visible=True)
            stored = evaluate_daily_alarms(self.site, a, reading)
        self.assertEqual(stored, ["High Consumption"])
        alarm = AlarmNotifications.objects.get(Alarm_type=AlarmNotifications.HIGH_CONSUMPTION)
        self.assertIn("threshold=150.00", alarm.to_do)


class AlarmLimitsApiTests(Data):
    URL = "/api/alarmLimits/"

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create(username="admin", UserType=1))

    def rows(self, body):
        return {r["aisle_name"]: r for r in body["aisles"]}

    def test_get_then_type_and_back_to_auto(self):
        self.days(self.a, [100] * 7)
        aisle_limits.store_for_site(self.site, today=TODAY)
        body = self.client.get(self.URL, {"site_id": self.site.id}).json()
        a = self.rows(body)["HB-LDB1"]
        self.assertEqual((a["normal_daily_kwh"], a["high_consumption_units"], a["bypass_units"], a["state"]),
                         (100.0, 150.0, 200.0, "worked out"))
        self.assertEqual((a["normal_from"], a["normal_to"]), ("2026/11/01", "2026/11/07"))
        self.assertEqual(body["settings"], {"limits_sample_days": 7, "high_consumption_gap_percent": 50.0,
                                            "light_buffer_percent": 20.0, "light_buffer_manual": False})
        body = self.client.post(self.URL, {"site_id": self.site.id, "aisle_id": self.a.id,
                                           "high_consumption_units": 175}, format="json").json()
        self.assertEqual((self.rows(body)["HB-LDB1"]["high_consumption_units"], self.rows(body)["HB-LDB1"]["state"]),
                         (175.0, "typed"))
        with mock.patch("wareApp.aisle_limits.date") as fake:
            fake.today.return_value = TODAY
            self.client.post(self.URL, {"site_id": self.site.id, "aisle_id": self.a.id, "auto": True}, format="json")
        self.assertEqual((self.reload(self.a).high_consumption_units, self.reload(self.a).limits_manual), (150.0, False))

    def test_settings_and_buffer_auto(self):
        body = self.client.post(self.URL, {"site_id": self.site.id, "settings": {
            "limits_sample_days": 5, "high_consumption_gap_percent": 40}}, format="json").json()
        self.assertEqual((body["settings"]["limits_sample_days"], body["settings"]["high_consumption_gap_percent"]), (5, 40.0))
        Site.objects.filter(pk=self.site.pk).update(light_buffer_manual=True)
        self.client.post(self.URL, {"site_id": self.site.id, "light_buffer_auto": True}, format="json")
        self.assertFalse(self.reload(self.site).light_buffer_manual)

    def test_bad_requests_and_permissions(self):
        for payload, text in [
            ({"site_id": 999999, "recalculate": True}, "valid site_id"),
            ({"site_id": self.site.id, "settings": {"limits_sample_days": 9}}, "limits_sample_days"),
            ({"site_id": self.site.id, "settings": {"high_consumption_gap_percent": 150}}, "high_consumption_gap_percent"),
            ({"site_id": self.site.id, "aisle_id": 999999, "high_consumption_units": 5}, "not an aisle"),
            ({"site_id": self.site.id, "aisle_id": self.a.id, "high_consumption_units": "x"}, "number"),
            ({"site_id": self.site.id}, "Give settings"),
        ]:
            response = self.client.post(self.URL, payload, format="json")
            self.assertEqual(response.status_code, 400, payload)
            self.assertIn(text, response.json()["msg"], payload)
        customer = APIClient()
        customer.force_authenticate(User.objects.create(username="c", UserType=4))
        self.assertEqual(customer.get(self.URL, {"site_id": self.site.id}).status_code, 403)


class BaselineSiteSettingsTests(TestCase):
    """Automatic baseline: aisles chosen, site visible to customers, live date (2026-12-02)."""

    def setUp(self):
        cache.clear()
        self.site = Site.objects.create(site_name="Setup", site_type=2, is_live=False, is_visible=False)
        self.x = AisleGroup.objects.create(site=self.site, aisleGroupName="X", is_active=False)
        self.y = AisleGroup.objects.create(site=self.site, aisleGroupName="Y", is_active=False)
        for aisle in (self.x, self.y):
            aisle.refresh_from_db()
            for i in range(3):
                DailySiteReading.objects.create(
                    associated_Site=self.site, aisle_group=aisle, leg_id=aisle.attached_leg_id, unit_consumption=50,
                    reading_for=date(2026, 10, 29) + timedelta(days=i), daily_baseline_value=0, energy_saved=0)

    def plan(self, **kw):
        return baseline_setup.plan(self.site, "2026/10/29", "2026/10/31", today=date(2026, 11, 5), **kw)

    def test_only_chosen_aisles_visible_and_live_date(self):
        the_plan = self.plan(legs=[self.x.attached_leg_id], site_visible=True, live_date="2026/11/02")
        self.assertEqual(the_plan.as_dict()["site_settings"]["new"], {"is_visible": True, "live_date": "2026/11/02"})
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            result = baseline_setup.apply(self.site, the_plan)
        self.site.refresh_from_db()
        self.x.refresh_from_db()
        self.y.refresh_from_db()
        self.assertEqual((self.x.is_active, self.y.is_active), (True, False))
        self.assertTrue(self.site.is_visible and self.site.is_live)
        self.assertEqual(self.site.live_date.date(), date(2026, 11, 2))
        self.assertTrue(result["site"]["is_visible"])
        self.assertEqual(SiteBaseline.objects.count(), 1)

    def test_live_date_defaults_to_the_start_date_and_is_checked(self):
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            baseline_setup.apply(self.site, self.plan())
        self.site.refresh_from_db()
        self.assertEqual(self.site.live_date.date(), date(2026, 11, 1))
        self.assertFalse(self.site.is_visible)   # not sent: kept
        with self.assertRaises(baseline_setup.BaselineSetupError):
            self.plan(live_date="2026/12/31")
        with self.assertRaises(baseline_setup.BaselineSetupError):
            self.plan(site_visible="maybe")

    def test_typed_buffer_is_kept_by_the_daily_job(self):
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            baseline_setup.apply(self.site, self.plan(light_buffer_percent=33))
        self.site.refresh_from_db()
        self.assertEqual((self.site.light_buffer_percent, self.site.light_buffer_manual), (33, True))
