"""10,000 kWh meter-glitch cap: saving (2) and submetering (5) sites only, never
WH-metering (1), on every write path (decided 2026-11-03)."""

from datetime import date, datetime, timedelta

from django.core.cache import cache
from django.test import TestCase

from wareApp.models import (
    AisleGroup,
    DailySiteReading,
    HourlySiteReading,
    Site,
    SiteBaseline,
    GARBAGE_READING_KWH,
    cap_reading,
    cap_reading_row,
    hour_counts_in_day,
    reading_capped,
    reading_limit,
)
from wareApp.mqtt import consumption, daily_consumption_recovery, hourly_consumption_recovery

CASES = ((1, False), (2, True), (5, True))  # (site_type, capped)


class SiteMixin:
    def setUp(self):
        cache.clear()

    def make_site(self, site_type):
        site = Site.objects.create(site_name=f"Cap site {site_type}", site_type=site_type)
        aisle = AisleGroup.objects.create(site=site, aisleGroupName="Main-Supply", is_active=True)
        aisle.refresh_from_db()
        SiteBaseline.objects.create(
            associated_site_id=site, leg_id=aisle.attached_leg_id, baseline_value=48.0,
            working_hours=24, baseline_from=date(2026, 1, 1),
        )
        return site, aisle


class ReadingCapTests(SiteMixin, TestCase):
    def test_rule(self):
        for site_type, capped in CASES + ((None, False), (3, False)):
            site = Site(site_type=site_type)
            self.assertEqual(reading_capped(site), capped, site_type)
            self.assertEqual(cap_reading(site, 25000.0), 0.0 if capped else 25000.0)
            self.assertEqual(cap_reading(site, 9999.0), 9999.0)

    def test_model_save(self):
        for site_type, capped in CASES:
            with self.subTest(site_type=site_type):
                site, aisle = self.make_site(site_type)
                at = datetime(2026, 11, 3, 10)
                hour = HourlySiteReading.objects.create(
                    associated_Site=site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                    unit_consumption=25000.0, hourly_baseline_value=2.0, energy_saved=0.0,
                    reading_from=at, reading_to=at + timedelta(minutes=59, seconds=59),
                )
                day = DailySiteReading.objects.create(
                    associated_Site=site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                    unit_consumption=60000.0, daily_baseline_value=48.0, energy_saved=0.0,
                    reading_for=at.date(),
                )
                hour.refresh_from_db()
                day.refresh_from_db()
                if capped:
                    self.assertEqual((hour.unit_consumption, hour.energy_saved), (0.0, 2.0))
                    self.assertEqual((day.unit_consumption, day.energy_saved), (0.0, 48.0))
                else:
                    self.assertEqual((hour.unit_consumption, day.unit_consumption), (25000.0, 60000.0))

    def test_live_packet_values(self):
        values = {"new_unit_consumption": 25000.0, "current_hour_consumption": 25000.0,
                  "previous_hour_consumption": 9000.0}
        for site_type, capped in CASES:
            capped_values = consumption._cap_warehouse_saving_values(Site(site_type=site_type), dict(values))
            self.assertEqual(capped_values["current_hour_consumption"], 0.0 if capped else 25000.0)
            self.assertEqual(capped_values["previous_hour_consumption"], 9000.0)

    def test_hourly_recovery(self):
        for site_type, capped in CASES:
            with self.subTest(site_type=site_type):
                site, aisle = self.make_site(site_type)
                message = (
                    f"Aisle_group_id : {aisle.attached_leg_id}; Recovery_Hours : 2026-11-02 01:00:00.000,"
                    f"2026-11-02 02:00:00.000,; Unit_consumptions : 30000,12.5,; GW_total_cumulative : 0"
                )
                with self.captureOnCommitCallbacks(execute=True):
                    hourly_consumption_recovery.handle_hourly_consumption_recovery_message(
                        site, site.id, "gw-1", message
                    )
                hours = dict(HourlySiteReading.objects.filter(associated_Site=site)
                             .values_list("reading_from__hour", "unit_consumption"))
                self.assertEqual(hours, {1: 0.0 if capped else 30000.0, 2: 12.5})

    def test_daily_recovery(self):
        for site_type, capped in CASES:
            with self.subTest(site_type=site_type):
                site, aisle = self.make_site(site_type)
                message = (
                    f"Aisle_group_id : {aisle.attached_leg_id}; Recovery_Dates : 2026-11-01,; "
                    f"Unit_consumptions : 45000,; GW_Total_cumulative : 0"
                )
                with self.captureOnCommitCallbacks(execute=True):
                    daily_consumption_recovery.handle_daily_consumption_recovery_message(
                        site, site.id, "gw-1", message
                    )
                day = DailySiteReading.objects.get(associated_Site=site)
                self.assertEqual(day.unit_consumption, 0.0 if capped else 45000.0)



class GarbageReadingTests(SiteMixin, TestCase):
    """"e values" (e.g. 2.03e28 kWh, site 116 on 27 Nov) are never stored, on any site type;
    above 10,000 kWh only on WH-metering (decided 2026-12-02)."""

    E_VALUE = 2.0268909529024e28
    ALL_TYPES = (1, 2, 5)

    def test_rule(self):
        self.assertEqual(reading_limit(Site(site_type=1)), GARBAGE_READING_KWH)
        self.assertEqual(reading_limit(Site(site_type=2)), 10000)
        for site_type in self.ALL_TYPES + (None, 3):
            site = Site(site_type=site_type)
            self.assertEqual(cap_reading(site, self.E_VALUE), 0.0, site_type)
            self.assertEqual(cap_reading(site, GARBAGE_READING_KWH + 1), 0.0, site_type)
        wh = Site(site_type=1)
        self.assertEqual(cap_reading(wh, 999_999.0), 999_999.0)   # WH-metering: kept up to the limit
        self.assertEqual(cap_reading(wh, 24190.2), 24190.2)       # real big hour (site 145)

    def test_model_save_and_bulk_row(self):
        for site_type in self.ALL_TYPES:
            with self.subTest(site_type=site_type):
                site, aisle = self.make_site(site_type)
                at = datetime(2026, 11, 27, 11)
                hour = HourlySiteReading.objects.create(
                    associated_Site=site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                    unit_consumption=self.E_VALUE, hourly_baseline_value=2.0, energy_saved=0.0,
                    reading_from=at, reading_to=at + timedelta(minutes=59, seconds=59),
                )
                hour.refresh_from_db()
                self.assertEqual((hour.unit_consumption, hour.energy_saved), (0.0, 2.0))
                row = HourlySiteReading(unit_consumption=self.E_VALUE, hourly_baseline_value=3.0, energy_saved=0.0)
                cap_reading_row(row, site)
                self.assertEqual((row.unit_consumption, row.energy_saved), (0, 3.0))

    def test_live_packet_values(self):
        values = {"new_unit_consumption": self.E_VALUE, "current_hour_consumption": self.E_VALUE,
                  "previous_hour_consumption": 12.0}
        for site_type in self.ALL_TYPES:
            got = consumption._cap_warehouse_saving_values(Site(site_type=site_type), dict(values))
            self.assertEqual(got["current_hour_consumption"], 0.0, site_type)
            self.assertEqual(got["new_unit_consumption"], 0.0, site_type)
            self.assertEqual(got["previous_hour_consumption"], 12.0)
        got = consumption._cap_warehouse_saving_values(
            Site(site_type=1), {"new_unit_consumption": 30000.0, "current_hour_consumption": 30000.0,
                                "previous_hour_consumption": 0.0})
        self.assertEqual(got["current_hour_consumption"], 30000.0)   # 10k+ stays on WH-metering

    def test_hourly_and_daily_recovery(self):
        for site_type in self.ALL_TYPES:
            with self.subTest(site_type=site_type):
                site, aisle = self.make_site(site_type)
                hourly = (
                    f"Aisle_group_id : {aisle.attached_leg_id}; Recovery_Hours : 2026-11-27 11:00:00.000,"
                    f"2026-11-27 12:00:00.000,; Unit_consumptions : 2.0268909529024e+28,12.5,; GW_total_cumulative : 0"
                )
                daily = (
                    f"Aisle_group_id : {aisle.attached_leg_id}; Recovery_Dates : 2026-11-26,; "
                    f"Unit_consumptions : 3.04568362318179e+35,; GW_Total_cumulative : 0"
                )
                with self.captureOnCommitCallbacks(execute=True):
                    hourly_consumption_recovery.handle_hourly_consumption_recovery_message(site, site.id, "gw-1", hourly)
                    daily_consumption_recovery.handle_daily_consumption_recovery_message(site, site.id, "gw-1", daily)
                hours = dict(HourlySiteReading.objects.filter(associated_Site=site)
                             .values_list("reading_from__hour", "unit_consumption"))
                self.assertEqual(hours, {11: 0.0, 12: 12.5})
                self.assertEqual(DailySiteReading.objects.get(associated_Site=site, reading_for=date(2026, 11, 26))
                                 .unit_consumption, 0.0)


class SpikeHourInDayTests(SiteMixin, TestCase):
    """An hour above the aisle's whole daily baseline is left out of the day total
    on saving / submetering sites (decided 2026-11-05)."""

    def test_rule(self):
        for site_type, skipped in CASES:
            site = Site(site_type=site_type)
            self.assertEqual(hour_counts_in_day(site, 3290.0, 57.7), not skipped)
            self.assertTrue(hour_counts_in_day(site, 5.0, 57.7))
            self.assertTrue(hour_counts_in_day(site, 3290.0, None))  # no baseline: counts
            self.assertTrue(hour_counts_in_day(site, 3290.0, 0))

    def test_http_recovery_day_total(self):
        from wareApp.recovery.processor import update_daily_from_hourly
        for site_type, skipped in CASES:
            with self.subTest(site_type=site_type):
                site, aisle = self.make_site(site_type)
                for hour, kwh in ((1, 1.0), (2, 3290.0), (3, 1.5)):
                    at = datetime(2026, 11, 2, hour)
                    HourlySiteReading.objects.create(
                        associated_Site=site, aisle_group=aisle, leg_id=aisle.attached_leg_id,
                        unit_consumption=kwh, reading_from=at, reading_to=at + timedelta(minutes=59, seconds=59),
                    )
                update_daily_from_hourly(site, aisle, aisle.attached_leg_id, date(2026, 11, 2))
                day = DailySiteReading.objects.get(associated_Site=site)
                self.assertEqual(day.unit_consumption, 2.5 if skipped else 3292.5)
