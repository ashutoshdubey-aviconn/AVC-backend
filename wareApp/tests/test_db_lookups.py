"""`__date` filters as a time range (wareApp/db_lookups.py, 2026-11-27): the same rows as
Django's `::date` cast, and SQL that can use the index on the column."""

from datetime import date, datetime

from django.db import connection
from django.db.models import DateField, F
from django.db.models.functions import Cast
from django.test import TestCase

from wareApp.models import AisleGroup, HourlySiteReading, RawLoadData, Site

TIMES = [
    datetime(2026, 11, 25, 23, 59, 59, 999999),
    datetime(2026, 11, 26, 0, 0),
    datetime(2026, 11, 26, 0, 0, 0, 1),
    datetime(2026, 11, 26, 12, 30),
    datetime(2026, 11, 26, 23, 59, 59, 999999),
    datetime(2026, 11, 27, 0, 0),
    datetime(2026, 11, 27, 23, 59, 59),
    datetime(2026, 11, 28, 0, 0),
]
DAY = date(2026, 11, 26)


class DateLookupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.site = Site.objects.create(site_name="Lookup site", site_type=2)
        cls.aisle = AisleGroup.objects.create(site=cls.site, aisleGroupName="A1")
        for moment in TIMES:
            HourlySiteReading.objects.create(associated_Site=cls.site, aisle_group=cls.aisle, leg_id="1",
                                             reading_from=moment, reading_to=moment)
            RawLoadData.objects.create(site=cls.site, aisle_group=cls.aisle, load_data=1.0, created=moment)

    def ids(self, queryset):
        return sorted(queryset.values_list("id", flat=True))

    def cast(self, model, field, lookup, value):
        """The old SQL: the column cast to a date, then compared."""
        return self.ids(model.objects.annotate(day=Cast(field, DateField())).filter(**{f"day__{lookup}": value}))

    def test_same_rows_as_the_date_cast(self):
        cases = [("exact", DAY), ("gt", DAY), ("gte", DAY), ("lt", DAY), ("lte", DAY),
                 ("range", (DAY, date(2026, 11, 27))), ("range", (DAY, DAY))]
        for model, field in ((HourlySiteReading, "reading_from"), (RawLoadData, "created")):
            for lookup, value in cases:
                with self.subTest(model=model.__name__, lookup=lookup, value=value):
                    new = self.ids(model.objects.filter(**{f"{field}__date__{lookup}": value}))
                    self.assertEqual(new, self.cast(model, field, lookup, value))
                    self.assertTrue(new or lookup == "lt")

    def test_exact_day_is_whole_day(self):
        rows = HourlySiteReading.objects.filter(reading_from__date=DAY).order_by("reading_from")
        self.assertEqual([r.reading_from.replace(tzinfo=None) for r in rows], TIMES[1:5])

    def test_datetime_and_string_values_count_as_their_day(self):
        expected = self.cast(HourlySiteReading, "reading_from", "exact", DAY)
        self.assertEqual(self.ids(HourlySiteReading.objects.filter(reading_from__date=datetime(2026, 11, 26, 18))),
                         expected)
        self.assertEqual(self.ids(HourlySiteReading.objects.filter(reading_from__date="2026-11-26")), expected)

    def test_exclude_keeps_other_days(self):
        kept = self.ids(HourlySiteReading.objects.exclude(reading_from__date=DAY))
        self.assertEqual(len(kept), len(TIMES) - 4)

    def test_sql_is_a_range_on_the_column(self):
        sql = str(HourlySiteReading.objects.filter(aisle_group=self.aisle, reading_from__date=DAY).query)
        self.assertNotIn("::date", sql)
        self.assertIn('"wareApp_hourlysitereading"."reading_from" >= ', sql)
        self.assertIn('"wareApp_hourlysitereading"."reading_from" < ', sql)

    def test_index_is_used(self):
        queryset = HourlySiteReading.objects.filter(aisle_group=self.aisle, reading_from__date=DAY)
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            plan = queryset.explain()
        self.assertIn("idx_hourly_aisle_reading_from", plan)
        self.assertIn("reading_from >=", plan)

    def test_expression_values_keep_djangos_sql(self):
        # F() on the right: not a plain day, so the cast stays (and still works).
        sql = str(HourlySiteReading.objects.filter(reading_from__date=F("reading_to__date")).query)
        self.assertIn("::date", sql)
        self.assertEqual(HourlySiteReading.objects.filter(reading_from__date=F("reading_to__date")).count(),
                         len(TIMES))

    def test_month_of_date_unchanged(self):
        self.assertEqual(HourlySiteReading.objects.filter(reading_from__date__month=11).count(), len(TIMES))
