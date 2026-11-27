"""Index and foreign-key changes of 2026-11-06 (migrations 0111-0113): a site lookup is still
served by an index on every table, and hourly readings are indexed by aisle +
time."""

from datetime import datetime

from django.db import connection
from django.test import TestCase

from wareApp.models import AisleGroup, DgFuelConsumptionData, HourlySiteReading, RawLoadData, Site

SITE_COLUMNS = (
    ("wareApp_rawloaddata", "site_id"),
    ("wareApp_hourlyloaddata", "site_id"),
    ("wareApp_hourlysitereading", "associated_Site_id"),
    ("wareApp_dgfuelconsumptiondata", "site_id"),
)


def indexes(table):
    with connection.cursor() as cursor:
        return connection.introspection.get_constraints(cursor, table)


class IndexTests(TestCase):
    def test_every_site_column_still_leads_an_index(self):
        for table, column in SITE_COLUMNS:
            with self.subTest(table=table):
                leading = [
                    name for name, info in indexes(table).items()
                    if info["index"] and info["columns"] and info["columns"][0] == column
                ]
                self.assertTrue(leading, f"{table}.{column} has no index starting with it")

    def test_single_site_index_dropped_where_covered(self):
        for table, column in SITE_COLUMNS:
            with self.subTest(table=table):
                found = indexes(table).values()
                covered = any(i["index"] and len(i["columns"]) >= 2 and i["columns"][0] == column for i in found)
                single = any(i["index"] and not i["unique"] and not i["primary_key"] and i["columns"] == [column]
                             for i in found)
                if covered:
                    self.assertFalse(single, f"{table}.{column}: redundant single index still there")

    def test_hourly_readings_indexed_by_aisle_and_time(self):
        found = indexes("wareApp_hourlysitereading")
        self.assertEqual(found["idx_hourly_aisle_reading_from"]["columns"], ["aisle_group_id", "reading_from"])
        self.assertFalse(any(i["index"] and i["columns"] == ["aisle_group_id"] for i in found.values()))


TELEMETRY_TABLES = (
    "wareApp_rawloaddata", "wareApp_hourlyloaddata", "wareApp_dailyloaddata",
    "wareApp_mainsdgloaddata", "wareApp_dgfuelconsumptiondata",
)


class TelemetryForeignKeyTests(TestCase):
    """Telemetry tables have no database-level foreign keys (migration 0113);
    business tables keep theirs; Django still cascades deletes."""

    def test_no_database_foreign_keys_on_telemetry_tables(self):
        for table in TELEMETRY_TABLES:
            with self.subTest(table=table):
                self.assertFalse([n for n, i in indexes(table).items() if i["foreign_key"]])
        self.assertTrue([n for n, i in indexes("wareApp_hourlysitereading").items() if i["foreign_key"]])

    def test_columns_still_indexed(self):
        for table in ("wareApp_rawloaddata", "wareApp_mainsdgloaddata"):
            with self.subTest(table=table):
                columns = {tuple(i["columns"][:1]) for i in indexes(table).values() if i["index"]}
                self.assertIn(("aisle_group_id",), columns)
                self.assertIn(("site_id",), columns)

    def test_django_still_cascades_and_sets_null(self):
        site = Site.objects.create(site_name="FK site", site_type=2)
        aisle = AisleGroup.objects.create(site=site, aisleGroupName="A1")
        RawLoadData.objects.create(site=site, aisle_group=aisle, load_data=1.0, created=datetime(2026, 11, 6))
        fuel = DgFuelConsumptionData.objects.create(site=site, aisle_group=aisle, epoch_time="1")
        HourlySiteReading.objects.create(associated_Site=site, aisle_group=aisle, leg_id="1",
                                         reading_from=datetime(2026, 11, 6), reading_to=datetime(2026, 11, 6, 0, 59))
        aisle.delete()
        self.assertFalse(RawLoadData.objects.exists())  # CASCADE, done by Django
        fuel.refresh_from_db()
        self.assertIsNone(fuel.aisle_group_id)  # SET_NULL, done by Django


class AutovacuumSettingsTests(TestCase):
    """Big telemetry tables are vacuumed after 1 % new rows, not 20 % (migration 0118)."""

    def options(self, table):
        with connection.cursor() as cursor:
            cursor.execute("select reloptions from pg_class where relname = %s", [table])
            return set(cursor.fetchone()[0] or [])

    def test_append_only_tables_vacuum_after_one_percent_inserts(self):
        for table in ("wareApp_rawloaddata", "wareApp_mainsdgloaddata", "wareApp_hourlyloaddata",
                      "wareApp_dgfuelconsumptiondata", "wareApp_hourlysitereading"):
            with self.subTest(table=table):
                self.assertTrue({"autovacuum_vacuum_insert_scale_factor=0.01",
                                 "autovacuum_vacuum_insert_threshold=10000"} <= self.options(table))

    def test_hourly_readings_cleaned_after_one_percent_dead_rows(self):
        self.assertIn("autovacuum_vacuum_scale_factor=0.01", self.options("wareApp_hourlysitereading"))
        # Migration 0121: the daily table too (its rows are updated all day).
        self.assertTrue({"autovacuum_vacuum_scale_factor=0.01", "autovacuum_vacuum_insert_scale_factor=0.01"}
                        <= self.options("wareApp_dailysitereading"))
        self.assertNotIn("autovacuum_vacuum_scale_factor=0.01", self.options("wareApp_rawloaddata"))


class LoadTimeIndexTests(TestCase):
    """Migration 0119: MainsDgLoadData by (site, created) and (aisle, created); BRIN on created."""

    def test_mainsdg_indexed_by_site_and_aisle_with_time(self):
        found = {tuple(i["columns"]) for i in indexes("wareApp_mainsdgloaddata").values() if i["index"]}
        self.assertIn(("site_id", "created"), found)
        self.assertIn(("aisle_group_id", "created"), found)
        self.assertNotIn(("site_id",), found)
        self.assertNotIn(("aisle_group_id",), found)

    def test_brin_on_created(self):
        for table, name in (("wareApp_rawloaddata", "brin_rawload_created"),
                            ("wareApp_hourlyloaddata", "brin_hourlyload_created"),
                            ("wareApp_mainsdgloaddata", "brin_mainsdg_created")):
            with self.subTest(table=table):
                index = indexes(table).get(name)
                self.assertIsNotNone(index)
                self.assertEqual(index["type"], "brin")
                self.assertEqual(index["columns"], ["created"])

    def test_aisle_day_uses_the_new_index(self):
        from wareApp.models import MainsDgLoadData
        site = Site.objects.create(site_name="Mains site", site_type=2)
        aisle = AisleGroup.objects.create(site=site, aisleGroupName="DG")
        MainsDgLoadData.objects.create(site=site, aisle_group=aisle, load_data=1.0, created=datetime(2026, 11, 26, 10))
        queryset = MainsDgLoadData.objects.filter(site=site, aisle_group=aisle, created__date=datetime(2026, 11, 26).date())
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            plan = queryset.explain()
        self.assertIn("idx_mainsdg_aisle_created", plan)
        self.assertEqual(queryset.count(), 1)


class DailyCoveringIndexTests(TestCase):
    """Migration 0120: daily totals by site or leg and period come from an index alone."""

    def test_site_and_leg_period_indexes(self):
        found = {tuple(i["columns"][:2]) for i in indexes("wareApp_dailysitereading").values() if i["index"]}
        self.assertIn(("associated_Site_id", "reading_for"), found)
        self.assertIn(("leg_id", "reading_for"), found)
        self.assertNotIn(("associated_Site_id",), {tuple(i["columns"]) for i in indexes("wareApp_dailysitereading").values()
                                                   if i["index"]})
        # The foreign key itself stays (business table).
        self.assertTrue([n for n, i in indexes("wareApp_dailysitereading").items()
                         if i["foreign_key"] and i["columns"] == ["associated_Site_id"]])

    def test_site_period_sum_is_index_only(self):
        from django.db.models import Sum
        from wareApp.models import DailySiteReading
        site = Site.objects.create(site_name="Daily site", site_type=2)
        # Like a real site: 30 aisles x 60 days, so stepping through every leg of the site in
        # (site, leg, date) costs more than one range of (site, date).
        from datetime import timedelta
        start = datetime(2026, 10, 1).date()
        DailySiteReading.objects.bulk_create([
            DailySiteReading(associated_Site=site, leg_id=str(leg), unit_consumption=5,
                             energy_saved=2 if (leg == 1 and day == 56) else 0,
                             reading_for=start + timedelta(days=day), is_visible=True)
            for leg in range(1, 31) for day in range(60)
        ])
        with connection.cursor() as cursor:
            cursor.execute('ANALYZE "wareApp_dailysitereading"')
        queryset = DailySiteReading.objects.filter(associated_Site=site, reading_for__range=("2026-11-01", "2026-11-30"))
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute("SET LOCAL enable_bitmapscan = off")
            plan = queryset.values("reading_for").annotate(s=Sum("energy_saved")).explain()
        # Index-only on a vacuumed table (as on test); in a fresh test table the visibility map
        # is empty, so the planner may pick a plain index scan of the same index.
        self.assertIn("using idx_daily_site_date", plan)
        self.assertEqual(queryset.aggregate(s=Sum("energy_saved"))["s"], 2)
