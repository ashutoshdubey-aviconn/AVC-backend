"""Automatic baseline setup of a site (decided 2026-11-05).

Replaces the manual steps (average the sample days per aisle, Set Baseline per
aisle, re-enter the value for every day since, tick AisleGroup.is_active, set
Site.is_live / baseline_date, fill in the site manager). One API call
(``POST /api/baselineSetup/``, wareApp/views/baseline.py):

1. ``plan``: per aisle, the daily consumption of each sample day and their
   average = the baseline. Days without data or with 0 kWh are left out of
   the average and listed as warnings; a value can be overridden per aisle.
   Changes nothing (preview).
2. ``apply`` (one transaction): SiteBaseline rows from ``effective_from``
   (an open previous baseline is closed the day before), the aisles active,
   the site live with its baseline date, site manager details when given, the
   site's NL operation hours when given (``operation_hours``, added 2026-11-26),
   and ``backfill``.
3. ``backfill``: from ``effective_from`` to now, every daily row gets the
   baseline and saving (= baseline - consumption) and every hourly row its
   hourly baseline (services/baseline.py rule) and saving. Run again ~6 min
   later by a Celery task, because workers may still hold the old baseline in
   their cache (site_cache, CONFIG_CACHE_TTL).

Merged sites (added 2026-11-26): the aisles are those the customer sees under the
site (``AisleGroup.virtual_siteID``), while each aisle's readings, baselines,
backfill and NL hours stay on its physical site (``AisleGroup.site``), where the
live code reads them (e.g. HB-LDB1 of site 195 shown under site 200).

Days before ``effective_from`` are not touched; no alarm or e-mail is raised
for backfilled days. Operation hours are a site setting, not dated: from the
apply on, live hours of NL aisles use them; hours before ``effective_from``
keep the hourly baseline they were stored with. See docs/consumption/BASELINE_SETUP.md.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Q

from wareApp.models import (
    AisleGroup,
    AisleLight,
    AlarmNotifications,
    DailySiteReading,
    HourlySiteReading,
    Site,
    SiteBaseline,
)
from wareApp import light_capacity
from wareApp.mqtt.services.baseline import effective_hours, is_emergency_supply

logger = logging.getLogger(__name__)

MAX_SAMPLE_DAYS = 31
BATCH = 2000


MAX_OPERATION_HOURS = 24


class BaselineSetupError(ValueError):
    """The request cannot be planned or applied (message is shown to the user).

    Origin: Ashu
    """


def parse_day(value, name):
    """Parses a day given as a date, YYYY/MM/DD or YYYY-MM-DD; raises a clear error naming the field
    when it can't.

    Origin: Ashu
    """
    if isinstance(value, date):
        return value
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(value), fmt).date()
        except (TypeError, ValueError):
            continue
    raise BaselineSetupError(f"{name}: expected YYYY/MM/DD, got {value!r}")


def _parse_time(value, name):
    """Parses HH:MM (or HH:MM:SS) into a time; raises a clear error naming the field.

    Origin: Ashu
    """
    if isinstance(value, time):
        return value
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(str(value).strip(), fmt).time()
        except (TypeError, ValueError):
            continue
    raise BaselineSetupError(f"operation_hours.{name}: expected HH:MM, got {value!r}")


def parse_operation_hours(value):
    """``{"hours": int, "start": time | None, "end": time | None}`` from the request, or None when not
    given. Hours 1-24; start and end come together, and their span must equal the hours (a window
    may cross midnight, e.g. 20:00-08:00 = 12 h).

    Origin: Ashu
    """
    if not value:
        return None
    if not isinstance(value, dict):
        raise BaselineSetupError("operation_hours: expected {\"hours\": .., \"start\": \"HH:MM\", \"end\": \"HH:MM\"}")
    try:
        hours = int(value.get("hours"))
    except (TypeError, ValueError):
        raise BaselineSetupError("operation_hours.hours: a whole number of hours (1-24) is needed") from None
    if not 1 <= hours <= MAX_OPERATION_HOURS:
        raise BaselineSetupError("operation_hours.hours: must be between 1 and 24")
    start, end = value.get("start"), value.get("end")
    if bool(start) != bool(end):
        raise BaselineSetupError("operation_hours: give both start and end, or neither")
    if start:
        start, end = _parse_time(start, "start"), _parse_time(end, "end")
        span = ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % (24 * 60) or 24 * 60
        if span != hours * 60:
            raise BaselineSetupError(
                f"operation_hours: {start:%H:%M}-{end:%H:%M} is {span / 60:g} h, not {hours} h"
            )
    return {"hours": hours, "start": start or None, "end": end or None}


def _hours_dict(hours, start, end):
    """Operation hours as JSON: hours and HH:MM start / end (None when not set).

    Origin: Ashu
    """
    return {"hours": hours, "start": f"{start:%H:%M}" if start else None, "end": f"{end:%H:%M}" if end else None}


@dataclass
class AislePlan:
    """Baseline plan for one aisle: the sampled daily kWh, their average, an optional manual override,
    warnings and working hours.

    Origin: Ashu
    """
    aisle: AisleGroup
    days: dict = field(default_factory=dict)  # day -> kWh or None (no row)
    average: float = None
    override: float = None
    warnings: list = field(default_factory=list)
    working_hours: float = 24
    hours: float = 24  # hours the daily baseline is spread over (24 for EL, else the NL operation hours)
    # Light groups [(label, watt, count)]: the ones sent with the request, else the aisle's saved ones
    # (2026-12-02); lights_given = sent with this request (saved on apply).
    light_groups: list = field(default_factory=list)
    lights_given: bool = False
    buffer_percent: float = light_capacity.DEFAULT_BUFFER_PERCENT

    def capacity(self):
        """Lights capacity of the aisle with the planned hours and buffer (wareApp/light_capacity.py).

        Origin: Ashu
        """
        return light_capacity.AisleCapacity(
            groups=tuple(self.light_groups), supply="EL" if is_emergency_supply(self.aisle.aisleGroupName) else "NL",
            hours=float(self.hours) if self.hours else None, buffer_percent=self.buffer_percent,
        )

    @property
    def value(self):
        """Baseline that will be saved: the manual override when given, else the sampled average.

        Origin: Ashu
        """
        return self.override if self.override is not None else self.average

    def as_dict(self):
        """The aisle plan as JSON for the baseline setup API (leg, name, days, average, override,
        warnings).

        Origin: Ashu
        """
        return {
            "leg_id": str(self.aisle.attached_leg_id),
            "aisle_name": self.aisle.aisleGroupName,
            "is_active": self.aisle.is_active,
            "days": {f"{day:%Y/%m/%d}": (None if kwh is None else round(kwh, 2)) for day, kwh in self.days.items()},
            "average": None if self.average is None else round(self.average, 2),
            "override": self.override,
            "baseline": None if self.value is None else round(self.value, 2),
            "hours": self.hours,
            "hourly_baseline": None if self.value is None or not self.hours else round(self.value / self.hours, 3),
            "data_site_id": self.aisle.site_id,
            "data_site_name": getattr(self.aisle.site, "site_name", ""),
            "lights": {
                "groups": [{"label": label, "watt": watt, "count": count} for label, watt, count in self.light_groups],
                "changed": self.lights_given,
                **{key: value for key, value in self.capacity().as_dict().items() if key not in ("supply", "hours")},
            },
            "warnings": self.warnings,
        }


@dataclass
class Plan:
    """Baseline setup plan for one site: sample period, the day the new baseline starts, one AislePlan
    per aisle and any errors.

    Origin: Ashu
    """
    site: object
    sample_from: date
    sample_to: date
    effective_from: date
    aisles: list
    errors: list = field(default_factory=list)
    operation_hours: dict = None  # new NL operation hours (parse_operation_hours), None = keep the site's
    light_buffer_percent: int = None  # new buffer % for other loads on top of the lights, None = keep
    site_visible: bool = None  # Site.is_visible (customer users see the site), None = keep (2026-12-02)
    live_date: date = None  # Site.live_date (saving counted from it), None = keep, else the start date
    notes: list = field(default_factory=list)  # shown, never blocking (e.g. hours also change other aisles)

    def data_sites(self):
        """Physical sites of the planned aisles (where readings, baselines and NL hours live), by id.

        Origin: Ashu
        """
        return {item.aisle.site_id: item.aisle.site for item in self.aisles}

    def hours_site(self):
        """The site whose NL hours apply: the only physical site, else the site itself.

        Origin: Ashu
        """
        sites = self.data_sites()
        return next(iter(sites.values())) if len(sites) == 1 else self.site

    def as_dict(self):
        """The site plan as JSON for the baseline setup API.

        Origin: Ashu
        """
        return {
            "site_id": self.site.id,
            "site_name": self.site.site_name,
            "sample_from": f"{self.sample_from:%Y/%m/%d}",
            "sample_to": f"{self.sample_to:%Y/%m/%d}",
            "effective_from": f"{self.effective_from:%Y/%m/%d}",
            "aisles": [aisle.as_dict() for aisle in self.aisles],
            "site_total": round(sum(a.value for a in self.aisles if a.value is not None), 2),
            "operation_hours": {
                "current": _hours_dict(self.hours_site().nl_operation_hours, self.hours_site().nl_operation_start_time,
                                       self.hours_site().nl_operation_end_time),
                "new": None if self.operation_hours is None else _hours_dict(**self.operation_hours),
                "site_ids": sorted(self.data_sites()),
            },
            "data_sites": [{"site_id": sid, "site_name": s.site_name} for sid, s in sorted(self.data_sites().items())],
            "light_buffer_percent": {"current": light_capacity.buffer_percent(self.site),
                                     "new": self.light_buffer_percent},
            "site_settings": {
                "current": {"is_live": bool(self.site.is_live), "is_visible": bool(self.site.is_visible),
                            "live_date": None if self.site.live_date is None else f"{self.site.live_date:%Y/%m/%d}"},
                "new": {"is_visible": self.site_visible,
                        "live_date": None if self.live_date is None else f"{self.live_date:%Y/%m/%d}"},
            },
            "notes": self.notes,
            "errors": self.errors,
        }


def plan(site, sample_from, sample_to, effective_from=None, legs=None, overrides=None, today=None,
         operation_hours=None, lights=None, light_buffer_percent=None, site_visible=None, live_date=None):
    """Work out the baseline per aisle (and the hourly baseline with the new operation hours when
    given); changes nothing.

    Origin: Ashu
    """
    today = today or date.today()
    sample_from = parse_day(sample_from, "sample_from")
    sample_to = parse_day(sample_to, "sample_to")
    if sample_to < sample_from:
        raise BaselineSetupError("sample_to is before sample_from")
    if (sample_to - sample_from).days + 1 > MAX_SAMPLE_DAYS:
        raise BaselineSetupError(f"at most {MAX_SAMPLE_DAYS} sample days")
    if sample_to >= today:
        raise BaselineSetupError("sample days must be complete days before today")
    effective_from = parse_day(effective_from, "effective_from") if effective_from else sample_to + timedelta(days=1)
    if effective_from > today:
        raise BaselineSetupError("effective_from cannot be in the future")
    overrides = {str(k): float(v) for k, v in (overrides or {}).items()}
    new_hours = parse_operation_hours(operation_hours)
    # Lights per leg (2026-12-02): {leg_id: [{label, watt, count}, ...]}; [] removes an aisle's lights.
    if lights is not None and not isinstance(lights, dict):
        raise BaselineSetupError("lights must be {leg_id: [{label, watt, count}, ...]}")
    lights = {str(leg): groups for leg, groups in (lights or {}).items()}
    new_buffer = (
        None if light_buffer_percent in (None, "")
        else light_capacity.whole_number(light_buffer_percent, "light_buffer_percent", 0,
                                         light_capacity.MAX_BUFFER_PERCENT)
    )

    aisles = shown_aisles(site)
    if legs:
        wanted = {str(leg) for leg in legs}
        unknown = wanted - {str(a.attached_leg_id) for a in aisles}
        if unknown:
            raise BaselineSetupError(f"unknown leg_id(s) for this site: {', '.join(sorted(unknown))}")
        aisles = [a for a in aisles if str(a.attached_leg_id) in wanted]
    if not aisles:
        raise BaselineSetupError("the site has no aisle groups")
    unknown = set(overrides) - {str(a.attached_leg_id) for a in aisles}
    if unknown:
        raise BaselineSetupError(f"overrides for unknown leg_id(s): {', '.join(sorted(unknown))}")
    unknown = set(lights) - {str(a.attached_leg_id) for a in aisles}
    if unknown:
        raise BaselineSetupError(f"lights for unknown leg_id(s): {', '.join(sorted(unknown))}")
    saved_lights = {}
    for g in AisleLight.objects.filter(aisle__in=aisles).order_by("id"):
        saved_lights.setdefault(g.aisle_id, []).append((g.label, g.watt, g.count))

    sample_days = [sample_from + timedelta(days=n) for n in range((sample_to - sample_from).days + 1)]
    legs_of = {str(a.attached_leg_id): a for a in aisles}
    # Readings live on each aisle's physical site: one filter per (site, its legs).
    by_site = _legs_by_site(aisles)
    daily = {
        (str(leg), day): kwh
        for leg, day, kwh in DailySiteReading.objects.filter(
            _on_sites(by_site, "associated_Site_id"), reading_for__gte=sample_from, reading_for__lte=sample_to,
        ).values_list("leg_id", "reading_for", "unit_consumption")
    }
    hours = {}
    for leg, at in HourlySiteReading.objects.filter(
        _on_sites(by_site, "associated_Site_id"),
        reading_from__gte=datetime.combine(sample_from, time.min),
        reading_from__lt=datetime.combine(sample_to + timedelta(days=1), time.min),
    ).values_list("leg_id", "reading_from"):
        hours[(str(leg), at.date())] = hours.get((str(leg), at.date()), 0) + 1
    meter_issues = set(
        (str(leg), created.date())
        for leg, created in AlarmNotifications.objects.filter(
            Alarm_type=AlarmNotifications.METER_READING_ISSUE,
            aisle_group__in=aisles,
            created_time__gte=datetime.combine(sample_from, time.min),
            created_time__lt=datetime.combine(sample_to + timedelta(days=1), time.min),
        ).values_list("aisle_group__attached_leg_id", "created_time")
    )
    later = {
        str(leg): baseline_from
        for leg, baseline_from in SiteBaseline.objects.filter(
            _on_sites(by_site, "associated_site_id_id"), baseline_from__gt=effective_from,
        ).values_list("leg_id", "baseline_from")
    }

    if site_visible not in (None, ""):
        if isinstance(site_visible, str):
            if site_visible.strip().lower() not in ("1", "0", "true", "false", "yes", "no"):
                raise BaselineSetupError("site_visible must be true or false")
            site_visible = site_visible.strip().lower() in ("1", "true", "yes")
        site_visible = bool(site_visible)
    else:
        site_visible = None
    live_day = parse_day(live_date, "live_date") if live_date else None
    if live_day and live_day > today:
        raise BaselineSetupError("live_date cannot be in the future")
    result = Plan(site, sample_from, sample_to, effective_from, [], operation_hours=new_hours,
                  light_buffer_percent=new_buffer, site_visible=site_visible, live_date=live_day)
    for leg, aisle in legs_of.items():
        item = AislePlan(aisle, override=overrides.get(leg))
        if leg in lights:
            item.light_groups = light_capacity.parse_groups(lights[leg], f"{aisle.aisleGroupName} ({leg})")
            item.lights_given = True
        else:
            item.light_groups = saved_lights.get(aisle.id, [])
        item.buffer_percent = float(new_buffer) if new_buffer is not None else light_capacity.buffer_percent(aisle.site)
        previous = (
            SiteBaseline.objects.filter(associated_site_id=aisle.site_id, leg_id=leg)
            .order_by("-baseline_from", "-id").values_list("working_hours", flat=True).first()
        )
        item.working_hours = previous or 24
        nl_hours = new_hours["hours"] if new_hours else aisle.site.nl_operation_hours
        item.hours = effective_hours(_Hours(nl_hours), aisle, item.working_hours) or 24
        used = []
        for day in sample_days:
            kwh = daily.get((leg, day))
            item.days[day] = kwh
            if kwh is None:
                item.warnings.append(f"{day:%d %b}: no data (left out)")
                continue
            if kwh <= 0:
                item.warnings.append(f"{day:%d %b}: 0 kWh (left out)")
                continue
            used.append(kwh)
            if hours.get((leg, day), 0) < 24:
                item.warnings.append(f"{day:%d %b}: only {hours.get((leg, day), 0)} of 24 hours stored")
            if (leg, day) in meter_issues:
                item.warnings.append(f"{day:%d %b}: Meter Reading Issue that day")
        item.average = sum(used) / len(used) if used else None
        most = item.capacity().max_daily_kwh
        if most is not None and item.value is not None and item.value > most:
            item.warnings.append(
                f"baseline {item.value:.2f} kWh is above the max the lights allow ({most:.2f} kWh/day)"
            )
        if item.value is None:
            result.errors.append(f"{aisle.aisleGroupName} ({leg}): no usable sample day - give an override")
        if leg in later:
            result.errors.append(
                f"{aisle.aisleGroupName} ({leg}): a later baseline starts {later[leg]:%Y/%m/%d}; "
                "choose an effective_from on or after it"
            )
        result.aisles.append(item)
    result.notes.extend(_notes(result))
    return result


def shown_aisles(site):
    """Aisles the customer sees under ``site`` (display site; an aisle without one shows under its
    physical site), physical site loaded.

    Origin: Ashu
    """
    return list(
        AisleGroup.objects.filter(Q(virtual_siteID=site) | Q(virtual_siteID__isnull=True, site=site))
        .select_related("site").order_by("id")
    )


def _legs_by_site(aisles):
    """``{physical site id: [leg ids]}`` of ``aisles``.

    Origin: Ashu
    """
    out = {}
    for aisle in aisles:
        out.setdefault(aisle.site_id, []).append(str(aisle.attached_leg_id))
    return out


def _on_sites(by_site, site_field):
    """One Q matching each physical site with only its own legs.

    Origin: Ashu
    """
    query = Q(pk__in=[])
    for site_id, legs in by_site.items():
        query |= Q(**{site_field: site_id, "leg_id__in": legs})
    return query


def _notes(the_plan):
    """Information for the person before Set baseline: aisles whose data is on another site, and
    NL hours that also change aisles outside this plan.

    Origin: Ashu
    """
    notes = []
    for site_id, data_site in sorted(the_plan.data_sites().items()):
        if site_id == the_plan.site.id:
            continue
        names = [i.aisle.aisleGroupName for i in the_plan.aisles if i.aisle.site_id == site_id]
        notes.append(f"{', '.join(names)}: shown under this site, data on site {site_id} ({data_site.site_name}); "
                     f"baselines are saved there")
    if the_plan.operation_hours:
        planned = {i.aisle.id for i in the_plan.aisles}
        for site_id, data_site in sorted(the_plan.data_sites().items()):
            others = [a.aisleGroupName for a in AisleGroup.objects.filter(site_id=site_id, is_active=True)
                      .exclude(id__in=planned).order_by("id") if not is_emergency_supply(a.aisleGroupName)]
            also = f"; they also change the hourly baseline of its other NL aisles: {', '.join(others)}" if others else ""
            if site_id != the_plan.site.id:
                notes.append(f"Operation hours are saved on site {site_id} ({data_site.site_name}), where these "
                             f"aisles' data is{also}")
            elif others:
                notes.append(f"Operation hours also change the hourly baseline of this site's other NL aisles: "
                             f"{', '.join(others)}")
    return notes


@dataclass
class _Hours:
    """Stand-in site for effective_hours() with the planned NL operation hours.

    Origin: Ashu
    """
    nl_operation_hours: int = None


def _set_baseline(site, aisle, value, working_hours, effective_from):
    """Saves one aisle's new baseline from effective_from: updates a row starting that same day,
    otherwise closes the open row the day before and adds a new one.

    Origin: Ashu
    """
    leg = str(aisle.attached_leg_id)
    rows = SiteBaseline.objects.filter(associated_site_id=site, leg_id=leg)
    same_day = rows.filter(baseline_from=effective_from).order_by("-id").first()
    if same_day is not None:
        same_day.baseline_value = value
        same_day.baseline_to = None
        same_day.aisle_group = aisle
        same_day.save()
        return "updated"
    for open_row in rows.filter(baseline_from__lt=effective_from).exclude(baseline_to__lt=effective_from):
        open_row.baseline_to = effective_from - timedelta(days=1)
        open_row.save()  # save(): drops the cached baselines (site_cache signal)
    SiteBaseline.objects.create(
        associated_site_id=site, aisle_group=aisle, leg_id=leg, baseline_value=value,
        working_hours=working_hours, baseline_from=effective_from,
    )
    return "created"


def backfill(site, effective_from, legs=None, until=None):
    """Baseline and saving of the daily and hourly rows from ``effective_from``.

    Uses the SiteBaseline rows directly (not the cache), so it is right inside
    the apply transaction. Returns ``{"daily": n, "hourly": n}`` rows changed.

    Origin: Ashu
    """
    effective_from = parse_day(effective_from, "effective_from")
    until = until or datetime.now()
    aisles = AisleGroup.objects.filter(site=site)
    if legs:
        aisles = aisles.filter(attached_leg_id__in=[str(leg) for leg in legs])
    changed = {"daily": 0, "hourly": 0}
    for aisle in aisles:
        leg = str(aisle.attached_leg_id)
        periods = list(
            SiteBaseline.objects.filter(associated_site_id=site, leg_id=leg)
            .exclude(baseline_to__lt=effective_from)
            .order_by("baseline_from").values_list("baseline_from", "baseline_to", "baseline_value", "working_hours")
        )
        if not periods:
            continue

        def daily_value(day):
            """Baseline value and working hours in force on a given day (latest period that covers it),
            or None.

            Origin: Ashu
            """
            for start, end, value, working_hours in reversed(periods):
                if start and start <= day and (end is None or day <= end):
                    return value, working_hours
            return None

        dirty = []
        for row in DailySiteReading.objects.filter(
            associated_Site=site, leg_id=leg, reading_for__gte=effective_from, reading_for__lte=until.date(),
        ):
            found = daily_value(row.reading_for)
            if found is None:
                continue
            baseline = found[0] if aisle.is_active else 0.0
            saved = (baseline - (row.unit_consumption or 0.0)) if aisle.is_active else 0.0
            if row.daily_baseline_value != baseline or row.energy_saved != saved:
                row.daily_baseline_value, row.energy_saved = baseline, saved
                dirty.append(row)
        DailySiteReading.objects.bulk_update(dirty, ["daily_baseline_value", "energy_saved"], batch_size=BATCH)
        changed["daily"] += len(dirty)

        dirty = []
        for row in HourlySiteReading.objects.filter(
            associated_Site=site, leg_id=leg,
            reading_from__gte=datetime.combine(effective_from, time.min), reading_from__lt=until,
        ).only("id", "reading_from", "unit_consumption", "hourly_baseline_value", "energy_saved").iterator(
            chunk_size=BATCH
        ):
            found = daily_value(row.reading_from.date())
            if found is None:
                continue
            hours = effective_hours(site, aisle, found[1]) or 24
            hourly = (found[0] / hours) if aisle.is_active else 0.0
            saved = (hourly - (row.unit_consumption or 0.0)) if aisle.is_active else 0.0
            if row.hourly_baseline_value != hourly or row.energy_saved != saved:
                row.hourly_baseline_value, row.energy_saved = hourly, saved
                dirty.append(row)
        HourlySiteReading.objects.bulk_update(dirty, ["hourly_baseline_value", "energy_saved"], batch_size=BATCH)
        changed["hourly"] += len(dirty)
    return changed


def apply(site, the_plan, manager=None, user=None, schedule_refresh=True):
    """Write the plan (one transaction); returns a summary dict.

    Origin: Ashu
    """
    if the_plan.errors:
        raise BaselineSetupError("; ".join(the_plan.errors))
    manager = manager or {}
    with transaction.atomic():
        baselines = {}
        for item in the_plan.aisles:
            aisle = item.aisle
            baselines[str(aisle.attached_leg_id)] = _set_baseline(
                aisle.site, aisle, item.value, item.working_hours, the_plan.effective_from
            )
            if not aisle.is_active:
                aisle.is_active = True
                aisle.save(update_fields=["is_active"])
        site.is_live = True
        # Live date (saving is counted from it): the one given, else kept, else the start date
        # (2026-12-02; was "now" when empty).
        if the_plan.live_date is not None:
            site.live_date = datetime.combine(the_plan.live_date, time.min)
        elif site.live_date is None:
            site.live_date = datetime.combine(the_plan.effective_from, time.min)
        if the_plan.site_visible is not None:
            site.is_visible = the_plan.site_visible
        site.baseline_date = datetime.combine(the_plan.effective_from, time.min)
        for key, attr in (("name", "site_manager"), ("contact", "site_manager_contact"), ("email", "site_manager_email")):
            if manager.get(key):
                setattr(site, attr, str(manager[key]).strip())
        site.save()
        data_sites = the_plan.data_sites()
        if the_plan.operation_hours:
            # NL hours are read from the physical site; set before backfill so the hourly rows from
            # effective_from use them (effective_hours).
            for data_site in data_sites.values():
                for target in ((data_site, site) if data_site.id == site.id else (data_site,)):
                    target.nl_operation_hours = the_plan.operation_hours["hours"]
                    target.nl_operation_start_time = the_plan.operation_hours["start"]
                    target.nl_operation_end_time = the_plan.operation_hours["end"]
                data_site.save(update_fields=["nl_operation_hours", "nl_operation_start_time", "nl_operation_end_time"])
        # Lights and their buffer (2026-12-02): only aisles whose lights came with the request.
        for item in the_plan.aisles:
            if item.lights_given:
                light_capacity.save_groups(item.aisle, item.light_groups)
        if the_plan.light_buffer_percent is not None:
            # Typed: the daily limits job keeps it (light_buffer_manual).
            Site.objects.filter(id__in={site.id, *data_sites}).update(
                light_buffer_percent=the_plan.light_buffer_percent, light_buffer_manual=True)
        changed = {"daily": 0, "hourly": 0}
        for site_id, legs in _legs_by_site([item.aisle for item in the_plan.aisles]).items():
            data_site = site if site_id == site.id else Site.objects.get(pk=site_id)
            done = backfill(data_site, the_plan.effective_from, legs)
            changed = {key: changed[key] + done[key] for key in changed}
            if schedule_refresh:
                transaction.on_commit(
                    lambda site_id=site_id, legs=legs: _schedule_refresh(site_id, the_plan.effective_from, legs))
    logger.warning(
        "Baseline setup applied: site=%s user=%s effective_from=%s sample=%s..%s values=%s backfill=%s "
        "operation_hours=%s lights=%s light_buffer_percent=%s",
        site.id, getattr(user, "username", None), the_plan.effective_from, the_plan.sample_from,
        the_plan.sample_to,
        {item.aisle.aisleGroupName: round(item.value, 2) for item in the_plan.aisles}, changed,
        the_plan.operation_hours,
        {item.aisle.aisleGroupName: item.light_groups for item in the_plan.aisles if item.lights_given},
        the_plan.light_buffer_percent,
    )
    return {"baselines": baselines, "backfill": changed, "site": {
        "is_live": site.is_live, "live_date": site.live_date, "baseline_date": site.baseline_date,
        "site_manager": site.site_manager, "site_manager_contact": site.site_manager_contact,
        "site_manager_email": site.site_manager_email, "is_visible": site.is_visible,
        "operation_hours": _hours_dict(the_plan.hours_site().nl_operation_hours, the_plan.hours_site().nl_operation_start_time,
                                       the_plan.hours_site().nl_operation_end_time),
    }}


def _schedule_refresh(site_id, effective_from, legs):
    """Queues the baseline backfill task 6 minutes later, after workers' cached baselines (5 min) have
    expired.

    Origin: Ashu
    """
    from wareApp.tasks import refresh_baseline_backfill

    # Workers may cache the old baseline for up to CONFIG_CACHE_TTL (300 s).
    refresh_baseline_backfill.apply_async(args=[site_id, f"{effective_from:%Y-%m-%d}", legs], countdown=360)
