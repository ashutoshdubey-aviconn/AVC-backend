"""`<datetime field>__date` filters written as a time range, so PostgreSQL can use the index.

Django turns `reading_from__date=day` into `reading_from::date = day`. PostgreSQL cannot use an
index on `reading_from` for that cast, so it reads every row of the aisle / site and casts each
one: on test the DG fuel "last hourly reading of the day" lookup read all 24,522 hourly rows of
an aisle (2.2 s) instead of one day's 24 (2026-11-27, docs/operations/DB_TUNING_2026-11-27.md).

These lookups give the same rows as the cast but as a range on the column itself, the way Django
already does it for `__year` (YearLookup):

    x__date=d          x >= d 00:00 AND x < d+1 00:00
    x__date__gte=d     x >= d 00:00
    x__date__gt=d      x >= d+1 00:00
    x__date__lte=d     x <  d+1 00:00
    x__date__lt=d      x <  d 00:00
    x__date__range=(a, b)   x >= a 00:00 AND x < b+1 00:00

The day boundaries are in the same time zone as the cast: the database session's (TIME_ZONE,
Asia/Kolkata) with USE_TZ = False; the current / given time zone with USE_TZ = True.
Anything else (a value that is an expression, e.g. F() or OuterRef(), `__date__month`, ...)
keeps Django's own SQL. Registered in WareappConfig.ready().

Origin: Ashu
"""

import datetime
import zoneinfo

from django.conf import settings
from django.db.models import DateTimeField, lookups
from django.db.models.functions import TruncDate
from django.utils import timezone


class _DayRangeMixin:
    def _days(self):
        values = list(self.rhs) if isinstance(self.rhs, (list, tuple)) else [self.rhs]
        if not (isinstance(self.lhs, TruncDate) and isinstance(self.lhs.lhs.output_field, DateTimeField)):
            return None
        if not values or not all(
            isinstance(v, datetime.date) and not isinstance(v, datetime.datetime) and v < datetime.date.max
            for v in values
        ):
            return None
        return values

    def _start_of(self, connection, day):
        value = datetime.datetime.combine(day, datetime.time.min)
        if settings.USE_TZ:
            tzname = self.lhs.get_tzname()
            tz = zoneinfo.ZoneInfo(tzname) if tzname else timezone.get_current_timezone()
            value = timezone.make_aware(value, tz)
        return connection.ops.adapt_datetimefield_value(value)

    def as_sql(self, compiler, connection):
        days = self._days()
        if days is None:
            return super().as_sql(compiler, connection)
        column, column_params = self.process_lhs(compiler, connection, self.lhs.lhs)
        conditions = []
        params = []
        for operator, day in self.bounds(days):
            conditions.append(f"{column} {operator} %s")
            params.extend(column_params)
            params.append(self._start_of(connection, day))
        return "(" + " AND ".join(conditions) + ")", params


def _next(day):
    return day + datetime.timedelta(days=1)


class DayExact(_DayRangeMixin, lookups.Exact):
    def bounds(self, days):
        return [(">=", days[0]), ("<", _next(days[0]))]


class DayGreaterThan(_DayRangeMixin, lookups.GreaterThan):
    def bounds(self, days):
        return [(">=", _next(days[0]))]


class DayGreaterThanOrEqual(_DayRangeMixin, lookups.GreaterThanOrEqual):
    def bounds(self, days):
        return [(">=", days[0])]


class DayLessThan(_DayRangeMixin, lookups.LessThan):
    def bounds(self, days):
        return [("<", days[0])]


class DayLessThanOrEqual(_DayRangeMixin, lookups.LessThanOrEqual):
    def bounds(self, days):
        return [("<", _next(days[0]))]


class DayRange(_DayRangeMixin, lookups.Range):
    def bounds(self, days):
        return [(">=", days[0]), ("<", _next(days[1]))]


def register():
    for lookup in (DayExact, DayGreaterThan, DayGreaterThanOrEqual, DayLessThan, DayLessThanOrEqual, DayRange):
        TruncDate.register_lookup(lookup)
