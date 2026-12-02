"""Automatic baseline setup (wareApp/baseline_setup.py, POST /api/baselineSetup/)."""

from datetime import date, datetime, time, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from wareApp import baseline_setup
from wareApp.models import AisleGroup, AisleLight, DailySiteReading, HourlySiteReading, Site, SiteBaseline, User

TODAY = date(2026, 11, 5)
SAMPLE = (date(2026, 10, 29), date(2026, 10, 31))


class SetupData(TestCase):
    """Site with two aisles, sample days 29-31 Oct and readings without a baseline since."""

    def setUp(self):
        cache.clear()
        self.site = Site.objects.create(site_name="Yusen test", site_type=2, is_live=False)
        self.fans = self.aisle("MTS-FANS(G+3)", active=False)
        self.el = self.aisle("MTS-EL", active=False)
        # Sample days: fans 150 / 152 / 153.28 kWh; EL misses 30 Oct and is 0 on 31 Oct.
        for day, kwh in zip(self.days(*SAMPLE), (150.0, 152.0, 153.28)):
            self.daily(self.fans, day, kwh)
            self.hours(self.fans, day, kwh / 24)
        self.daily(self.el, date(2026, 10, 29), 45.0)
        self.daily(self.el, date(2026, 10, 31), 0.0)
        # After the baseline date: readings stored without a baseline (as on main).
        for day in self.days(date(2026, 11, 1), TODAY):
            for aisle in (self.fans, self.el):
                self.daily(aisle, day, 30.0)
                self.hours(aisle, day, 1.25)

    # helpers
    def aisle(self, name, active):
        aisle = AisleGroup.objects.create(site=self.site, aisleGroupName=name, is_active=active)
        aisle.refresh_from_db()
        return aisle

    @staticmethod
    def days(first, last):
        return [first + timedelta(days=n) for n in range((last - first).days + 1)]

    def daily(self, aisle, day, kwh):
        DailySiteReading.objects.create(
            associated_Site=self.site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
            unit_consumption=kwh, reading_for=day, daily_baseline_value=0, energy_saved=0, is_visible=True,
        )

    def hours(self, aisle, day, kwh):
        for hour in range(24):
            at = datetime.combine(day, time(hour))
            HourlySiteReading.objects.create(
                associated_Site=self.site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                unit_consumption=kwh, reading_from=at, reading_to=at + timedelta(minutes=59, seconds=59),
                hourly_baseline_value=0, energy_saved=0, is_visible=True,
            )

    def plan(self, **kw):
        kw.setdefault("today", TODAY)
        return baseline_setup.plan(self.site, "2026/10/29", "2026/10/31", **kw)

    def leg(self, aisle):
        return str(aisle.attached_leg_id)


class BaselineSetupTests(SetupData):
    def test_preview_averages_sample_days_and_changes_nothing(self):
        the_plan = self.plan()
        fans, el = {a.aisle.aisleGroupName: a for a in the_plan.aisles}.values()
        self.assertEqual(the_plan.effective_from, date(2026, 11, 1))  # day after the samples
        self.assertAlmostEqual(fans.average, (150.0 + 152.0 + 153.28) / 3)
        self.assertEqual(fans.warnings, [])
        self.assertEqual(el.average, 45.0)  # only 29 Oct is usable
        self.assertIn("30 Oct: no data (left out)", el.warnings)
        self.assertIn("31 Oct: 0 kWh (left out)", el.warnings)
        self.assertIn("29 Oct: only 0 of 24 hours stored", el.warnings)
        self.assertEqual(the_plan.errors, [])
        self.assertFalse(SiteBaseline.objects.exists())
        self.assertFalse(AisleGroup.objects.filter(is_active=True).exists())

    def test_apply_does_every_step_and_backfills_from_the_baseline_date(self):
        SiteBaseline.objects.create(  # an old open baseline of the fans aisle
            associated_site_id=self.site, aisle_group=self.fans, leg_id=self.leg(self.fans),
            baseline_value=500.0, baseline_from=date(2026, 9, 1),
        )
        with mock.patch.object(baseline_setup, "_schedule_refresh") as refresh, \
                self.captureOnCommitCallbacks(execute=True):
            result = baseline_setup.apply(
                self.site, self.plan(overrides={self.leg(self.el): 44.97}),
                {"name": "Site Manager", "contact": "+91 90000 00000", "email": "manager@example.com"},
            )
        refresh.assert_called_once()
        value = (150.0 + 152.0 + 153.28) / 3
        old, new = SiteBaseline.objects.filter(leg_id=self.leg(self.fans)).order_by("baseline_from")
        self.assertEqual((old.baseline_to, new.baseline_from, new.baseline_to), (date(2026, 10, 31), date(2026, 11, 1), None))
        self.assertAlmostEqual(new.baseline_value, value)
        self.assertEqual(SiteBaseline.objects.get(leg_id=self.leg(self.el)).baseline_value, 44.97)
        self.assertEqual(AisleGroup.objects.filter(site=self.site, is_active=True).count(), 2)
        self.site.refresh_from_db()
        self.assertTrue(self.site.is_live)
        self.assertIsNotNone(self.site.live_date)
        self.assertEqual(self.site.baseline_date, datetime(2026, 11, 1))
        self.assertEqual(self.site.site_manager_email, "manager@example.com")
        # Daily rows from 1 Nov: baseline and saving; before 1 Nov untouched.
        day = DailySiteReading.objects.get(leg_id=self.leg(self.fans), reading_for=date(2026, 11, 3))
        self.assertAlmostEqual(day.daily_baseline_value, value)
        self.assertAlmostEqual(day.energy_saved, value - 30.0)
        before = DailySiteReading.objects.get(leg_id=self.leg(self.fans), reading_for=date(2026, 10, 31))
        self.assertEqual((before.daily_baseline_value, before.energy_saved), (0, 0))
        # Hourly rows from 1 Nov: daily / 24 (no NL hours on this site; EL is 24 h anyway).
        hour = HourlySiteReading.objects.get(leg_id=self.leg(self.el), reading_from=datetime(2026, 11, 2, 9))
        self.assertAlmostEqual(hour.hourly_baseline_value, 44.97 / 24)
        self.assertAlmostEqual(hour.energy_saved, 44.97 / 24 - 1.25)
        self.assertEqual(result["backfill"]["daily"], 2 * 5)

    def test_nl_hours_spread_the_daily_baseline(self):
        Site.objects.filter(pk=self.site.pk).update(nl_operation_hours=12)
        self.site.refresh_from_db()
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            baseline_setup.apply(self.site, self.plan(overrides={self.leg(self.el): 44.97}))
        fans_hour = HourlySiteReading.objects.get(leg_id=self.leg(self.fans), reading_from=datetime(2026, 11, 2, 9))
        el_hour = HourlySiteReading.objects.get(leg_id=self.leg(self.el), reading_from=datetime(2026, 11, 2, 9))
        self.assertAlmostEqual(fans_hour.hourly_baseline_value, (150.0 + 152.0 + 153.28) / 3 / 12)  # NL aisle
        self.assertAlmostEqual(el_hour.hourly_baseline_value, 44.97 / 24)  # EL aisle: always 24 h

    def test_operation_hours_given_with_the_setup(self):
        hours = {"hours": 12, "start": "08:00", "end": "20:00"}
        the_plan = self.plan(overrides={self.leg(self.el): 44.97}, operation_hours=hours)
        fans, el = {a.aisle.aisleGroupName: a for a in the_plan.aisles}.values()
        self.assertEqual((fans.hours, el.hours), (12, 24))  # NL aisle uses the new hours, EL stays 24 h
        body = the_plan.as_dict()
        self.assertEqual({k: body["operation_hours"][k] for k in ("current", "new")},
                         {"current": {"hours": None, "start": None, "end": None}, "new": hours})
        self.site.refresh_from_db()
        self.assertIsNone(self.site.nl_operation_hours)  # preview changes nothing
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            result = baseline_setup.apply(self.site, the_plan)
        self.site.refresh_from_db()
        self.assertEqual((self.site.nl_operation_hours, self.site.nl_operation_start_time,
                          self.site.nl_operation_end_time), (12, time(8), time(20)))
        self.assertEqual(result["site"]["operation_hours"], hours)
        fans_hour = HourlySiteReading.objects.get(leg_id=self.leg(self.fans), reading_from=datetime(2026, 11, 2, 9))
        self.assertAlmostEqual(fans_hour.hourly_baseline_value, (150.0 + 152.0 + 153.28) / 3 / 12)

    def test_operation_hours_checks(self):
        night = baseline_setup.parse_operation_hours({"hours": 12, "start": "20:00", "end": "08:00"})
        self.assertEqual((night["start"], night["end"]), (time(20), time(8)))  # across midnight
        self.assertEqual(baseline_setup.parse_operation_hours({"hours": "10"})["start"], None)
        self.assertIsNone(baseline_setup.parse_operation_hours(None))
        for bad, text in (({"hours": 0}, "between 1 and 24"), ({"hours": 25}, "between 1 and 24"),
                          ({"hours": "x"}, "whole number"), ({"hours": 12, "start": "08:00"}, "both start and end"),
                          ({"hours": 10, "start": "08:00", "end": "20:00"}, "is 12 h, not 10 h"),
                          ({"hours": 12, "start": "8 am", "end": "20:00"}, "expected HH:MM")):
            with self.assertRaisesMessage(baseline_setup.BaselineSetupError, text):
                baseline_setup.parse_operation_hours(bad)

    def test_same_date_again_updates_the_baseline(self):
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            baseline_setup.apply(self.site, self.plan())
            baseline_setup.apply(self.site, self.plan(overrides={self.leg(self.el): 50.0}))
        self.assertEqual(SiteBaseline.objects.filter(leg_id=self.leg(self.el)).count(), 1)
        self.assertEqual(SiteBaseline.objects.get(leg_id=self.leg(self.el)).baseline_value, 50.0)
        day = DailySiteReading.objects.get(leg_id=self.leg(self.el), reading_for=date(2026, 11, 2))
        self.assertEqual((day.daily_baseline_value, day.energy_saved), (50.0, 20.0))

    def test_refused_cases(self):
        SiteBaseline.objects.create(
            associated_site_id=self.site, aisle_group=self.el, leg_id=self.leg(self.el),
            baseline_value=40.0, baseline_from=date(2026, 11, 3),
        )
        the_plan = self.plan()
        self.assertTrue(any("a later baseline starts 2026/11/03" in e for e in the_plan.errors))
        with self.assertRaises(baseline_setup.BaselineSetupError):
            baseline_setup.apply(self.site, the_plan)
        with self.assertRaises(baseline_setup.BaselineSetupError):
            baseline_setup.plan(self.site, "2026/10/31", "2026/10/29", today=TODAY)  # reversed
        with self.assertRaises(baseline_setup.BaselineSetupError):
            baseline_setup.plan(self.site, "2026/11/04", "2026/11/05", today=TODAY)  # today not complete
        with self.assertRaises(baseline_setup.BaselineSetupError):
            self.plan(legs=["999999"])

    def test_aisle_without_sample_data_needs_an_override(self):
        empty = self.aisle("MTS-NEW", active=False)
        the_plan = self.plan()
        self.assertTrue(any(e.startswith("MTS-NEW") for e in the_plan.errors))
        self.assertEqual(self.plan(overrides={self.leg(empty): 10.0}).errors, [])

    def test_refresh_task_runs_the_backfill_again(self):
        from wareApp.tasks import refresh_baseline_backfill
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            baseline_setup.apply(self.site, self.plan())
        HourlySiteReading.objects.filter(reading_from=datetime(2026, 11, 4, 10)).update(hourly_baseline_value=0)
        with mock.patch("wareApp.tasks.close_old_connections"):  # keep the test's connection
            out = refresh_baseline_backfill(self.site.id, "2026-11-01")
        self.assertIn("'hourly': 2", out)


class BaselineSetupApiTests(SetupData):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create(username="admin", UserType=1))
        self.body = {"site_id": self.site.id, "sample_from": "2026/10/29", "sample_to": "2026/10/31",
                     "overrides": {self.leg(self.el): 44.97}}

    def test_preview_then_apply(self):
        preview = self.client.post("/api/baselineSetup/", self.body, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertFalse(preview.data["applied"])
        self.assertEqual(preview.data["plan"]["effective_from"], "2026/11/01")
        self.assertFalse(SiteBaseline.objects.exists())
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            applied = self.client.post("/api/baselineSetup/", {**self.body, "apply": True}, format="json")
        self.assertEqual(applied.status_code, 200)
        self.assertTrue(applied.data["applied"])
        self.assertEqual(SiteBaseline.objects.count(), 2)

    def test_operation_hours_through_the_api(self):
        body = {**self.body, "operation_hours": {"hours": 10, "start": "09:00", "end": "19:00"}}
        preview = self.client.post("/api/baselineSetup/", body, format="json")
        self.assertEqual(preview.data["plan"]["operation_hours"]["new"], {"hours": 10, "start": "09:00", "end": "19:00"})
        fans = next(a for a in preview.data["plan"]["aisles"] if a["aisle_name"] == "MTS-FANS(G+3)")
        self.assertEqual(fans["hours"], 10)
        self.assertAlmostEqual(fans["hourly_baseline"], round((150.0 + 152.0 + 153.28) / 3 / 10, 3))
        bad = self.client.post("/api/baselineSetup/", {**self.body, "operation_hours": {"hours": 30}}, format="json")
        self.assertEqual(bad.status_code, 400)
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            self.client.post("/api/baselineSetup/", {**body, "apply": True}, format="json")
        self.site.refresh_from_db()
        self.assertEqual(self.site.nl_operation_hours, 10)

    def test_only_super_admin_and_bad_input(self):
        other = APIClient()
        other.force_authenticate(User.objects.create(username="customer", UserType=4))
        self.assertEqual(other.post("/api/baselineSetup/", self.body, format="json").status_code, 403)
        bad = self.client.post("/api/baselineSetup/", {**self.body, "sample_to": "31-10-2026"}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("sample_to", bad.data["error"])


class BaselineLightsTests(SetupData):
    """Lights asked during the automatic baseline (2026-12-02): shown in the preview with the max units,
    saved on apply; the buffer % too."""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create(username="admin", UserType=1))
        self.body = {"site_id": self.site.id, "sample_from": "2026/10/29", "sample_to": "2026/10/31",
                     "overrides": {self.leg(self.el): 44.97}}

    def aisle_of(self, response, name):
        return next(a for a in response.data["plan"]["aisles"] if a["aisle_name"] == name)

    def test_preview_shows_lights_and_warns_when_baseline_is_above_the_max(self):
        # EL 24 h: 10 x 100 W = 1 kW -> 24 kWh, +20 % = 28.8 kWh/day; its baseline 44.97 is above.
        body = {**self.body, "lights": {self.leg(self.el): [{"label": "Highbay", "watt": 100, "count": 10}]}}
        preview = self.client.post("/api/baselineSetup/", body, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        el = self.aisle_of(preview, "MTS-EL")
        self.assertEqual(el["lights"]["groups"], [{"label": "Highbay", "watt": 100, "count": 10}])
        self.assertTrue(el["lights"]["changed"])
        self.assertEqual((el["lights"]["connected_kw"], el["lights"]["expected_daily_kwh"], el["lights"]["max_daily_kwh"]),
                         (1.0, 24.0, 28.8))
        self.assertIn("above the max the lights allow (28.80 kWh/day)", " ".join(el["warnings"]))
        fans = self.aisle_of(preview, "MTS-FANS(G+3)")
        self.assertEqual((fans["lights"]["groups"], fans["lights"]["changed"], fans["lights"]["max_daily_kwh"]),
                         ([], False, None))
        self.assertEqual(preview.data["plan"]["light_buffer_percent"], {"current": 20.0, "new": None})
        self.assertFalse(AisleLight.objects.exists())   # preview changes nothing

    def test_apply_saves_lights_and_buffer(self):
        AisleLight.objects.create(aisle=self.fans, label="old", watt=18, count=5)
        body = {**self.body, "light_buffer_percent": 30, "lights": {
            self.leg(self.el): [{"label": "Tube", "watt": 20, "count": 40}, {"label": "Highbay", "watt": 200, "count": 2}]}}
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            applied = self.client.post("/api/baselineSetup/", {**body, "apply": True}, format="json")
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(list(AisleLight.objects.filter(aisle=self.el).values_list("label", "watt", "count")),
                         [("Tube", 20, 40), ("Highbay", 200, 2)])
        # Aisles not sent keep their lights.
        self.assertEqual(list(AisleLight.objects.filter(aisle=self.fans).values_list("watt", "count")), [(18, 5)])
        self.site.refresh_from_db()
        self.assertEqual(self.site.light_buffer_percent, 30)
        # 1.2 kW x 24 h = 28.8 x 1.3 = 37.44
        self.assertEqual(self.aisle_of(applied, "MTS-EL")["lights"]["max_daily_kwh"], 37.44)

    def test_empty_list_removes_an_aisles_lights(self):
        AisleLight.objects.create(aisle=self.el, watt=40, count=10)
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            self.client.post("/api/baselineSetup/", {**self.body, "apply": True, "lights": {self.leg(self.el): []}},
                             format="json")
        self.assertFalse(AisleLight.objects.exists())

    def test_bad_lights_are_refused_and_nothing_is_set(self):
        cases = [
            ({"lights": {"99999": []}}, "lights for unknown leg_id"),
            ({"lights": {self.leg(self.el): [{"watt": 0, "count": 1}]}}, "MTS-EL"),
            ({"lights": [1]}, "lights must be"),
            ({"light_buffer_percent": 900}, "light_buffer_percent"),
        ]
        for extra, text in cases:
            response = self.client.post("/api/baselineSetup/", {**self.body, **extra, "apply": True}, format="json")
            self.assertEqual(response.status_code, 400, extra)
            self.assertIn(text, response.data["error"], extra)
        self.assertFalse(SiteBaseline.objects.exists())
        self.assertFalse(AisleLight.objects.exists())


class MergedSiteTests(SetupData):
    """Aisles of physical site 195 shown under display site 200 (virtual_siteID), as on main."""

    def setUp(self):
        super().setUp()
        self.display = Site.objects.create(site_name="Highbay display", site_type=2, is_live=True)
        AisleGroup.objects.filter(pk=self.fans.pk).update(virtual_siteID=self.display)
        self.fans.refresh_from_db()

    def test_display_site_plans_its_shown_aisles_with_data_from_the_physical_site(self):
        the_plan = baseline_setup.plan(self.display, "2026/10/29", "2026/10/31", today=TODAY)
        self.assertEqual([a.aisle.aisleGroupName for a in the_plan.aisles], ["MTS-FANS(G+3)"])
        self.assertAlmostEqual(the_plan.aisles[0].average, (150.0 + 152.0 + 153.28) / 3)  # read on site 195
        body = the_plan.as_dict()
        self.assertEqual(body["aisles"][0]["data_site_id"], self.site.id)
        self.assertTrue(any("data on site" in n for n in body["notes"]))
        # The physical site's own page no longer lists the aisle shown elsewhere.
        own = baseline_setup.plan(self.site, "2026/10/29", "2026/10/31", today=TODAY,
                                  overrides={self.leg(self.el): 45.0})
        self.assertEqual([a.aisle.aisleGroupName for a in own.aisles], ["MTS-EL"])

    def test_apply_saves_baselines_and_backfill_on_the_physical_site(self):
        with mock.patch.object(baseline_setup, "_schedule_refresh") as refresh, \
                self.captureOnCommitCallbacks(execute=True):
            baseline_setup.apply(self.display, baseline_setup.plan(self.display, "2026/10/29", "2026/10/31", today=TODAY))
        self.assertEqual(refresh.call_args.args[0], self.site.id)  # refresh runs on the physical site
        row = SiteBaseline.objects.get(leg_id=self.leg(self.fans))
        self.assertEqual(row.associated_site_id_id, self.site.id)  # where the live code reads it
        day = DailySiteReading.objects.get(leg_id=self.leg(self.fans), reading_for=date(2026, 11, 2))
        self.assertAlmostEqual(day.daily_baseline_value, (150.0 + 152.0 + 153.28) / 3)
        self.display.refresh_from_db()
        self.assertIsNotNone(self.display.baseline_date)  # site settings on the display site

    def test_operation_hours_go_to_the_physical_site_with_a_note(self):
        AisleGroup.objects.create(site=self.site, aisleGroupName="MTS-GF", is_active=True)
        hours = {"hours": 12, "start": "08:00", "end": "20:00"}
        the_plan = baseline_setup.plan(self.display, "2026/10/29", "2026/10/31", today=TODAY, operation_hours=hours)
        self.assertTrue(any("saved on site" in n and "MTS-GF" in n for n in the_plan.notes))
        with mock.patch.object(baseline_setup, "_schedule_refresh"):
            baseline_setup.apply(self.display, the_plan)
        self.site.refresh_from_db()
        self.display.refresh_from_db()
        self.assertEqual((self.site.nl_operation_hours, self.display.nl_operation_hours), (12, None))
        hour = HourlySiteReading.objects.get(leg_id=self.leg(self.fans), reading_from=datetime(2026, 11, 2, 9))
        self.assertAlmostEqual(hour.hourly_baseline_value, (150.0 + 152.0 + 153.28) / 3 / 12)


class SaveBaselineFirstTimeTests(TestCase):
    def test_first_baseline_of_an_aisle_no_longer_crashes(self):
        site = Site.objects.create(site_name="First baseline", site_type=2)
        aisle = AisleGroup.objects.create(site=site, aisleGroupName="RPC-F1")
        aisle.refresh_from_db()
        DailySiteReading.objects.create(
            associated_Site=site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
            unit_consumption=10.0, reading_for=date(2026, 11, 1),
        )
        client = APIClient()
        client.force_authenticate(User.objects.create(username="admin2", UserType=1))
        response = client.post("/api/saveBaseline/", {
            "siteId": site.id, "legId": "RPC-F1", "baselineValue": 25.0, "date": "2026/11/01",
        }, format="json")
        self.assertEqual(response.data["result"], 1)
        row = SiteBaseline.objects.get()
        self.assertEqual((row.leg_id, row.baseline_value), (str(aisle.attached_leg_id), 25.0))
        self.assertEqual(DailySiteReading.objects.get().daily_baseline_value, 25.0)


class ManualBaselineMergedSiteTests(TestCase):
    """The old Baseline page (saveBaseline / fetchBaseline / baselineHistory) on a display site."""

    def setUp(self):
        self.physical = Site.objects.create(site_name="Vizag inventory", site_type=2)
        self.display = Site.objects.create(site_name="Vizag highbay", site_type=2)
        self.own = AisleGroup.objects.create(site=self.physical, aisleGroupName="MTS-GF")
        self.shown = AisleGroup.objects.create(site=self.physical, aisleGroupName="HB-LDB1", virtual_siteID=self.display)
        for aisle in (self.own, self.shown):
            aisle.refresh_from_db()
            DailySiteReading.objects.create(
                associated_Site=self.physical, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                unit_consumption=10.0, reading_for=date(2026, 11, 1),
            )
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create(username="admin3", UserType=1))

    def test_display_site_page_reads_and_writes_on_the_physical_site(self):
        fetched = self.client.post("/api/fetchBaseline/", {"site_id": self.display.id, "date": "2026/11/01"}, format="json")
        self.assertEqual([(r["aisle_name"], r["current_consumption"]) for r in fetched.data["data"]], [("HB-LDB1", 10.0)])
        saved = self.client.post("/api/saveBaseline/", {
            "siteId": self.display.id, "legId": "HB-LDB1", "baselineValue": 30.0, "date": "2026/11/01",
        }, format="json")
        self.assertEqual(saved.data["result"], 1)
        row = SiteBaseline.objects.get(leg_id=str(self.shown.attached_leg_id))
        self.assertEqual(row.associated_site_id_id, self.physical.id)
        self.assertEqual(DailySiteReading.objects.get(aisle_group=self.shown).daily_baseline_value, 30.0)
        history = self.client.post("/api/baselineHistory/", {"site_id": self.display.id}, format="json")
        self.assertEqual(history.data["Data"], [{"name": "HB-LDB1", "data": [30.0]}])
        own_page = self.client.post("/api/baselineHistory/", {"site_id": self.physical.id}, format="json")
        self.assertEqual(own_page.data["Data"], [])  # HB-LDB1 shows under the display site only
        bad = self.client.post("/api/saveBaseline/", {
            "siteId": self.display.id, "legId": "MTS-GF", "baselineValue": 5.0, "date": "2026/11/01",
        }, format="json")
        self.assertEqual(bad.status_code, 400)
