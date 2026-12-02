"""Daily consumption alarms of one aisle (Phase E, docs/alarm-feature-plan.md).

Evaluated once a day is complete: from the live path when the next day's first
reading arrives, and again after recovery rewrites a past day. Every alarm is
stored at most once per site, aisle, type and day, so re-evaluating is safe.

Rules (decided 2026-10-20):

* No baseline for the day, or a day before the baseline start: no alarm.
* Bypassed (11): consumption >= the aisle's daily baseline x
  ``ALARM_BYPASS_DEFAULT_PERCENT`` % (default 100: no saving at all that day),
  or >= ``site.bypass_consumption_units`` when the site sets it (override).
  It supersedes High Consumption for that day, so High covers 75-100 %.
  (Changed 2026-10-23: before, Bypassed fired only with the site value set.)
* High Consumption (7): consumption >= the aisle's own limit
  (``AisleGroup.high_consumption_units``: normal + ``site.high_consumption_gap_percent`` %
  of (baseline - normal), normal = 7-day average after going live; or typed;
  wareApp/aisle_limits.py, 2026-12-02 / 03),
  else >= ``site.high_consumption_units``, else >= baseline x
  ``site.high_consumption_baseline_percent`` (default 75 %).
* Low Consumption (8): consumption < baseline x (1 - ``site.min_threshold_value`` %);
  only for sites that set ``min_threshold_value``.
  Not automatic on purpose: low consumption is the normal result (median
  aisle-day uses ~17 % of its baseline), so a default would flood alarms.
* Operation Hours Increased (12): NL aisles of sites with NL hours and a
  start/end time; an hour counts as active at >= 0.01 kWh. Raised when an
  active hour falls outside the window or there are more active hours than
  ``nl_operation_hours``. A High Consumption alarm on the same day names it
  as the cause.
* Above Max Possible Consumption (18, decided 2026-12-02): the day's stored
  consumption is above what the aisle's lights can use - connected load x hours
  (EL 24 h, NL the site's NL hours) + the site's ``light_buffer_percent`` (default
  20 %) for other loads (wareApp/light_capacity.py). Only aisles with light
  groups (AisleLight); needs no baseline; the value is kept as reported.

Per site and type an AlarmSetting (wareApp/mqtt/services/alarm_policy.py) can override these
rules (decided 2026-10-27): Off = not raised; Manual = its threshold in kWh per
day (Bypassed, High, Low); Auto = from the baseline only (Bypassed x
ALARM_BYPASS_DEFAULT_PERCENT, High x the site's or default percent, Low below
baseline less the site's or ALARM_LOW_CONSUMPTION_DEFAULT_PERCENT). Without a
setting the rules above apply unchanged.

E-mail: an alarm that also fired the day before is e-mailed again only when
its consumption is more than the repeat tolerance worse than the last e-mail.

Bypassed is also checked during the day (decided 2026-10-28): as soon as an
aisle's running total for today reaches its bypass threshold the alarm is
raised (check_intraday_bypass, called by the live consumption path). It is
still one alarm per aisle per day, so the day-end check then finds it.

High, Low and Bypassed belong to their day only: e-mailed every day they
happen (no comparison with the day before) and closed at the end of the day
they were raised (alarm_closer.py).

Unreliable data (decided 2026-10-30): Bypassed and High Consumption do not
count spikes - an hour above the aisle's whole daily baseline, or the
first hour after a data gap (it carries the gap's consumption, spread by hand)
- and are not raised on a day the aisle has a Meter Reading Issue.
"""

import logging
from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.cache import cache

from wareApp.mqtt.services import alarm_policy, alarm_sites
from wareApp.models import AlarmNotifications, AlarmSetting, HourlySiteReading
from wareApp.mqtt.services.baseline import baseline_info, effective_hours, is_emergency_supply
from wareApp.mqtt.services.notifications import notify
from wareApp.sendmail import send_alarm_email

logger = logging.getLogger(__name__)

HIGH_CONSUMPTION = 7
LOW_CONSUMPTION = 8
BYPASSED = 11
OPERATION_HOURS_INCREASED = 12
ABOVE_MAX_POSSIBLE = 18


def _high_percent(site):
    """High Consumption limit in % of baseline: the site's value or
    ALARM_HIGH_CONSUMPTION_DEFAULT_PERCENT (75).

    Origin: Ashu
    """
    value = getattr(site, "high_consumption_baseline_percent", None)
    if value is not None:
        return value
    return getattr(settings, "ALARM_HIGH_CONSUMPTION_DEFAULT_PERCENT", 75)


def _bypass_threshold(site, baseline):
    """``(threshold_kwh, how)`` for the Bypassed alarm, or (None, None).

    The site's ``bypass_consumption_units`` overrides; otherwise the aisle's
    own daily baseline x ALARM_BYPASS_DEFAULT_PERCENT %. No baseline, no alarm.

    Origin: Ashu
    """
    value = getattr(site, "bypass_consumption_units", None)
    if value is not None:
        return value, "site setting"
    if not baseline:
        return None, None
    percent = getattr(settings, "ALARM_BYPASS_DEFAULT_PERCENT", 100)
    return baseline * percent / 100, f"{percent:g} % of baseline"


def _threshold(site, alarm_type, legacy, auto):
    """``(threshold_kwh, how)`` from the site's AlarmSetting, or (None, None).

    ``legacy()`` and ``auto()`` return ``(value, how)`` for "no setting" and Auto.

    Origin: Ashu
    """
    mode = alarm_policy.mode(site.id, alarm_type)
    if mode == AlarmSetting.OFF:
        return None, None
    if mode == AlarmSetting.MANUAL:
        manual = alarm_policy.manual_threshold(site.id, alarm_type)
        if manual is not None:
            return manual, "manual setting"
        return legacy()
    if mode == AlarmSetting.AUTO:
        return auto()
    return legacy()


def _bypass_auto(baseline):
    """Automatic Bypassed limit: ALARM_BYPASS_DEFAULT_PERCENT (100) % of the baseline, with its label.

    Origin: Ashu
    """
    percent = getattr(settings, "ALARM_BYPASS_DEFAULT_PERCENT", 100)
    return (baseline * percent / 100, f"{percent:g} % of baseline") if baseline else (None, None)


def bypass_threshold_for(site, baseline):
    """``(threshold_kwh, how)`` of the Bypassed alarm (setting, site field or baseline).

    Origin: Ashu
    """
    return _threshold(
        site, BYPASSED, lambda: _bypass_threshold(site, baseline), lambda: _bypass_auto(baseline)
    )


METER_READING_ISSUE = 10
# High priority (decided 2026-11-02): Bypassed, High Consumption, Operation
# Hours Increased (and Meter Reading Issue / Consumption Spike, raised
# elsewhere). Low Consumption stays Medium.
HIGH_PRIORITY_TYPES = frozenset({BYPASSED, HIGH_CONSUMPTION, OPERATION_HOURS_INCREASED, ABOVE_MAX_POSSIBLE})
# Alarms that belong to one day only: active that day, e-mailed every day they
# happen, closed at the end of the day they were raised (alarm_closer.py).
EVERY_DAY_TYPES = frozenset({HIGH_CONSUMPTION, LOW_CONSUMPTION, BYPASSED, ABOVE_MAX_POSSIBLE})


def priority_of(alarm_type):
    """Alarm priority of a consumption alarm type: high or medium.

    Origin: Ashu
    """
    if alarm_type in HIGH_PRIORITY_TYPES:
        return AlarmNotifications.PRIORITY_HIGH
    return AlarmNotifications.PRIORITY_MEDIUM


SPIKE_HOUR_FACTOR = 3


def spike_hours(site, aisle_group, day, daily_baseline):
    """``[(hour, kWh)]`` of ``day`` that Bypassed / High do not count.

    * An hour above the aisle's whole daily baseline (impossible in one hour:
      a meter jump).
    * A spike hour: the first hour after a data gap (no reading the hour
      before) that is more than SPIKE_HOUR_FACTOR x the median of the day's
      other hours and more than 2 x the aisle's normal hour (daily baseline /
      24; 1 kWh without a baseline) - it carries the gap's consumption. A
      normal-sized hour after a gap (e.g. our own server was down) still counts.

    Origin: Ashu
    """
    return verified_day_total(site, aisle_group, day, daily_baseline)[1]


def _hour_rows(site, aisle_group, day):
    """``(reading_from, kWh)`` of the aisle from two days before ``day`` to its end:
    yesterday's hours show whether ``day`` starts after a data gap.

    Origin: Ashu
    """
    start = datetime.combine(day, time.min)
    return list(HourlySiteReading.objects.filter(
        associated_Site=site, leg_id=aisle_group.attached_leg_id,
        reading_from__gte=start - timedelta(days=2), reading_from__lt=start + timedelta(days=1),
    ).order_by("reading_from").values_list("reading_from", "unit_consumption"))


def verified_day_total(site, aisle_group, day, daily_baseline, stored_total=None):
    """``(counted kWh, [(hour, kWh)] spikes)`` of ``day``, from the hourly rows.

    Bypassed / High are verified with this, not with the stored daily row
    (decided 2026-11-16): a copied or old daily total can still contain a
    spike hour or a meter jump. The day's hours are added up and every spike
    hour (a jump, or a spike hour after a gap found by looking back into
    yesterday's hours) is left out. A day without any hourly row (e.g. stored
    by a daily recovery packet) cannot be verified: ``stored_total`` is used.

    Origin: Ashu
    """
    start = datetime.combine(day, time.min)
    rows = _hour_rows(site, aisle_group, day)
    spikes = [(spike.at, spike.kwh) for spike in find_spikes(rows, start, daily_baseline)]
    end = start + timedelta(days=1)
    day_rows = [kwh or 0.0 for at, kwh in rows if start <= at < end]
    if not day_rows and stored_total is not None:
        return stored_total, spikes
    return sum(day_rows) - sum(kwh for _, kwh in spikes), spikes


class Spike:
    """One spike: ``kind`` "jump" (meter jump) or "spike_hour" (after a data gap); ``previous`` = last reading before it.

    Origin: Ashu
    """

    __slots__ = ("at", "kwh", "kind", "previous")

    def __init__(self, at, kwh, kind, previous):
        """One spike hour: time, kWh, kind (spike or meter jump) and the previous hour's kWh.

        Origin: Ashu
        """
        self.at, self.kwh, self.kind, self.previous = at, kwh, kind, previous


def find_spikes(rows, day_start, daily_baseline):
    """Spike hours of the day starting at ``day_start``.

    ``rows``: ``(reading_from, kWh)`` of one aisle in time order, from before
    the day (to see a gap at its start) to its end.

    Origin: Ashu
    """
    today = [kwh or 0.0 for at, kwh in rows if at >= day_start]
    spikes, previous = [], None
    for at, kwh in rows:
        if day_start <= at < day_start + timedelta(days=1) and kwh:
            spike_hour = False
            # After a gap a big hour is a spike hour, even above the whole daily baseline: it carries
            # the gap's energy (decided 2026-11-20; before, it was called a meter jump).
            if previous is None or at - previous > timedelta(hours=1):
                others = sorted(value for value in today if value != kwh)
                median = others[len(others) // 2] if others else 0.0
                minimum = 2 * daily_baseline / 24 if daily_baseline else 1.0
                spike_hour = median > 0 and kwh > SPIKE_HOUR_FACTOR * median and kwh > minimum
            if spike_hour:
                spikes.append(Spike(at, kwh, "spike_hour", previous))
            elif daily_baseline and kwh > daily_baseline:
                spikes.append(Spike(at, kwh, "jump", previous))
        previous = at
    return spikes


def meter_issue_on(site, aisle_group, day):
    # By aisle only: the alarm may be stored under the aisle's display site (alarm_sites).
    """True when a Meter Reading Issue alarm was raised for the aisle on that day.

    Origin: Ashu
    """
    start = datetime.combine(day, time.min)
    return AlarmNotifications.objects.filter(
        aisle_group=aisle_group, Alarm_type=METER_READING_ISSUE,
        created_time__gte=start, created_time__lt=start + timedelta(days=1),
    ).exists()


def _spike_note(spikes):
    """Spikes as short text, e.g. '14:00 820.50 kWh'.

    Origin: Ashu
    """
    return ", ".join(f"{at:%H:%M} {kwh:.2f} kWh" for at, kwh in spikes)


def _activity_threshold():
    """kWh above which an hour counts as activity (ALARM_ACTIVITY_THRESHOLD_KWH, 0.01).

    Origin: Ashu
    """
    return getattr(settings, "ALARM_ACTIVITY_THRESHOLD_KWH", 0.01)


def _in_window(hour, start, end):
    """Hour start ``hour`` lies in [start, end); the window may cross midnight.

    Origin: Ashu
    """
    if start.hour == end.hour:
        return True
    if start.hour < end.hour:
        return start.hour <= hour < end.hour
    return hour >= start.hour or hour < end.hour


def operation_hours_check(site, aisle_group, day):
    """Return ``(active_hours, extra_hours)`` for an NL aisle, or None when not evaluated.

    Origin: Ashu
    """
    if is_emergency_supply(getattr(aisle_group, "aisleGroupName", "")):
        return None
    nl_hours = getattr(site, "nl_operation_hours", None)
    start = getattr(site, "nl_operation_start_time", None)
    end = getattr(site, "nl_operation_end_time", None)
    if not (nl_hours and start and end):
        return None
    day_start = datetime.combine(day, datetime.min.time())
    active = sorted(
        reading_from.hour
        for reading_from in HourlySiteReading.objects.filter(
            associated_Site=site,
            leg_id=aisle_group.attached_leg_id,
            reading_from__gte=day_start,
            reading_from__lt=day_start + timedelta(days=1),
            unit_consumption__gte=_activity_threshold(),
        ).values_list("reading_from", flat=True)
    )
    extra = [hour for hour in active if not _in_window(hour, start, end)]
    if extra or len(active) > nl_hours:
        return active, extra
    return None


def _record(site, aisle_group, day, alarm_type, title, to_do, details,
            value=None, worse_when_higher=True):
    """Stores (or repeats) a daily consumption alarm under the aisle's display site and e-mails it
    according to the site's alarm settings.

    Origin: Ashu
    """
    day_start = datetime.combine(day, datetime.min.time())
    # Stored and e-mailed under the aisle's display site (merged sites,
    # alarm_sites); looked up by aisle, which belongs to one site only.
    target = alarm_sites.display_site(aisle_group, site)
    if target.id != site.id and alarm_policy.is_off(target.id, alarm_type):
        return False
    # One alarm per aisle, type and day - also after it was closed at the end
    # of its day (the after-midnight day-end check must not add a second one).
    if AlarmNotifications.objects.filter(
        aisle_group=aisle_group,
        Alarm_type=alarm_type,
        created_time__gte=day_start,
        created_time__lt=day_start + timedelta(days=1),
    ).exists():
        return False
    meter_id = str(aisle_group.attached_leg_id or "")
    # The same alarm the day before (not cleared): compare with its last e-mail.
    last_value = (
        AlarmNotifications.objects.filter(
            aisle_group=aisle_group,
            Alarm_type=alarm_type,
            created_time=day_start - timedelta(days=1),
        )
        .values_list("notified_value", flat=True)
        .first()
    )
    if alarm_type in EVERY_DAY_TYPES:
        # Belongs to its own day: e-mailed every day it happens (no comparison
        # with the day before; decided 2026-11-02).
        send = True
    else:
        send = alarm_policy.should_email(
            last_value, value, worse_when_higher, alarm_policy.tolerance_percent(site.id, alarm_type)
        )
    AlarmNotifications.objects.create(
        created_by=None,
        user_level=2,
        site_id=target,
        object_type=4,
        object_id=int(meter_id) if meter_id.isdigit() else None,
        aisle_group=aisle_group,
        Alarm_type=alarm_type,
        Alarm_priority=priority_of(alarm_type),
        created_time=day_start,
        to_do=to_do[:200],
        # Carry the last e-mailed value forward when this one is not e-mailed.
        notified_value=value if send else last_value,
    )
    if send:
        notify(
            send_alarm_email,
            title,
            target.id,
            [
                ["Aisle group", getattr(aisle_group, "aisleGroupName", ""), False],
                *([["Aisle's site", f"{site.site_name} ({site.id})", False]] if target.id != site.id else []),
                ["Leg", meter_id, False],
                ["Date", str(day), False],
                *details,
            ],
            alarm_type,
        )
    logger.warning(
        "Consumption alarm stored: site=%s leg_id=%s aisle_group_name=%s date=%s alarm=%s emailed=%s %s",
        target.id if target.id == site.id else f"{target.id} (aisle's site {site.id})",
        meter_id,
        getattr(aisle_group, "aisleGroupName", ""),
        day,
        title,
        send,
        to_do,
    )
    return True


def check_above_max_possible(site, aisle_group, day, consumption):
    """Above Max Possible Consumption (18, decided 2026-12-02): the day's stored consumption is
    above the most the aisle's lights can use (connected load x hours + the site's buffer %,
    wareApp/light_capacity.py). Only for aisles with light groups; the value is kept as reported.
    Returns True when the alarm was stored.

    Origin: Ashu
    """
    if alarm_policy.is_off(site.id, ABOVE_MAX_POSSIBLE):
        return False
    from wareApp import light_capacity

    cap = light_capacity.capacity(aisle_group, site=site, day=day)
    limit = cap.max_daily_kwh
    if limit is None or consumption <= limit:
        return False
    return _record(
        site, aisle_group, day, ABOVE_MAX_POSSIBLE, "Above Max Possible Consumption Alarm",
        f"Above max possible: consumption={consumption:.2f}, max={limit:.2f} "
        f"({cap.lights} lights, {cap.connected_kw:.3f} kW x {cap.hours:g} h + {cap.buffer_percent:g}%).",
        [
            ["Supply", f"{cap.supply} ({cap.hours:g} h)", False],
            ["Consumption (kWh)", f"{consumption:.2f}", True],
            ["Lights", f"{cap.lights} ({', '.join(f'{c} x {w} W' for _, w, c in cap.groups)})", False],
            ["Connected load (kW)", f"{cap.connected_kw:.3f}", False],
            ["Expected units (kWh)", f"{cap.expected_daily_kwh:.2f}", False],
            ["Max possible (kWh)", f"{limit:.2f} (+{cap.buffer_percent:g}% buffer)", False],
        ],
        value=consumption,
    )


def evaluate_daily_alarms(site, aisle_group, daily_reading):
    """Every daily alarm of one aisle for the day (see _evaluate_daily_alarms), plus Above Max
    Possible Consumption.

    Origin: Ashu
    """
    day = daily_reading.reading_for
    consumption = daily_reading.unit_consumption or 0.0
    # Needs no baseline, so it is checked apart from the baseline alarms (decided 2026-12-02).
    above_max = check_above_max_possible(site, aisle_group, day, consumption)
    stored = _evaluate_daily_alarms(site, aisle_group, daily_reading)
    return (["Above Max Possible Consumption"] if above_max else []) + stored


def _evaluate_daily_alarms(site, aisle_group, daily_reading):
    """Evaluate all daily alarms of one aisle for ``daily_reading.reading_for``.

    Returns the titles of the alarms stored by this call.

    Origin: Ashu
    """
    day = daily_reading.reading_for
    consumption = daily_reading.unit_consumption or 0.0
    leg_id = aisle_group.attached_leg_id
    info = baseline_info(site.id, leg_id, day)
    if info is None:
        logger.debug("Consumption alarms skipped, no baseline: site=%s leg=%s date=%s", site.id, leg_id, day)
        return []
    baseline, working_hours, baseline_from = info
    if baseline_from and day < baseline_from:
        return []

    supply = "EL" if is_emergency_supply(getattr(aisle_group, "aisleGroupName", "")) else "NL"
    hours = effective_hours(site, aisle_group, working_hours)
    common = [
        ["Supply", f"{supply} ({hours} h)", False],
        ["Consumption (kWh)", f"{consumption:.2f}", True],
        ["Daily baseline (kWh)", f"{baseline:.2f}", False],
    ]
    stored = []

    # Bypassed / High count only reliable hours (see module docstring).
    unreliable_day = meter_issue_on(site, aisle_group, day)
    # Verified from the hourly rows, not the stored daily total (see verified_day_total).
    counted, spikes = verified_day_total(site, aisle_group, day, baseline, stored_total=consumption)
    common = common + [["Counted from hourly data (kWh)", f"{counted:.2f}", True]]
    if spikes:
        common = common + [["Not counted (spikes)", _spike_note(spikes), False]]

    bypass, bypass_how = bypass_threshold_for(site, baseline)
    if bypass is not None and not unreliable_day and counted >= bypass:
        if _record(
            site, aisle_group, day, BYPASSED, "Bypassed (No Saving) Alarm",
            f"Bypassed: consumption={counted:.2f}, threshold={bypass:.2f} ({bypass_how}), baseline={baseline:.2f}.",
            common + [["Bypass threshold (kWh)", f"{bypass:.2f} ({bypass_how})", False]],
            value=counted,
        ):
            stored.append("Bypassed")
        return stored

    hours_check = (
        None
        if alarm_policy.is_off(site.id, OPERATION_HOURS_INCREASED)
        else operation_hours_check(site, aisle_group, day)
    )
    if hours_check is not None:
        active, extra = hours_check
        if _record(
            site, aisle_group, day, OPERATION_HOURS_INCREASED, "Operation Hours Increased Alarm",
            f"Operation hours increased: active={len(active)} h (NL {site.nl_operation_hours} h), "
            f"outside window={len(extra)} h.",
            common + [
                ["NL window", f"{site.nl_operation_start_time:%H:%M}-{site.nl_operation_end_time:%H:%M} ({site.nl_operation_hours} h)", False],
                ["Active hours", f"{len(active)}", True],
                ["Active outside window", ", ".join(f"{hour:02d}:00" for hour in extra) or "-", bool(extra)],
            ],
            value=float(len(active)),
        ):
            stored.append("Operation Hours Increased")

    def high_auto():
        """Automatic High Consumption limit: baseline x the site's high %.

        Origin: Ashu
        """
        return (baseline * _high_percent(site) / 100, "baseline") if baseline else (None, None)

    def high_legacy():
        """High Consumption limit: the aisle's own (normal + gap % of the saving, or typed; 2026-12-03),
        else the site's fixed units, else the automatic one.

        Origin: Ashu
        """
        aisle_units = getattr(aisle_group, "high_consumption_units", None)
        if aisle_units:
            return aisle_units, "aisle limit"
        units = getattr(site, "high_consumption_units", None)
        return (units, "site setting") if units is not None else high_auto()

    high, _ = _threshold(site, HIGH_CONSUMPTION, high_legacy, high_auto)
    if high is not None and not unreliable_day and counted >= high:
        cause = " Cause: operation hours increased." if hours_check is not None else ""
        if _record(
            site, aisle_group, day, HIGH_CONSUMPTION, "High Consumption Alarm",
            f"High consumption: consumption={counted:.2f}, threshold={high:.2f}, baseline={baseline:.2f}.{cause}",
            common + [["High threshold (kWh)", f"{high:.2f}", False]]
            + ([["Cause", "Operation hours increased", True]] if cause else []),
            value=counted,
        ):
            stored.append("High Consumption")
        return stored

    def low_from(percent):
        """Low Consumption limit: baseline less the given %.

        Origin: Ashu
        """
        if percent is None or not baseline:
            return None, None
        return baseline * (1 - percent / 100), f"baseline less {percent:g}%"

    def low_auto():
        """Automatic Low Consumption limit from the site's minimum % or
        ALARM_LOW_CONSUMPTION_DEFAULT_PERCENT (90).

        Origin: Ashu
        """
        percent = getattr(site, "min_threshold_value", None)
        if percent is None:
            percent = getattr(settings, "ALARM_LOW_CONSUMPTION_DEFAULT_PERCENT", 90)
        return low_from(percent)

    low, low_how = _threshold(
        site, LOW_CONSUMPTION, lambda: low_from(getattr(site, "min_threshold_value", None)), low_auto
    )
    if low is not None:
        if consumption < low:
            if _record(
                site, aisle_group, day, LOW_CONSUMPTION, "Low Consumption Alarm",
                f"Low consumption: consumption={consumption:.2f}, minimum={low:.2f}, baseline={baseline:.2f}.",
                common + [["Minimum (kWh)", f"{low:.2f} ({low_how})", False]],
                value=consumption,
                worse_when_higher=False,
            ):
                stored.append("Low Consumption")
    return stored


def check_intraday_bypass(site, aisle_group, day, consumption, now=None):
    """Raise Bypassed as soon as today's running total reaches the threshold.

    Called by the live consumption path for today's daily row. Returns True
    when the alarm was stored now. A cache flag skips aisles already done today.

    Origin: Ashu
    """
    done_key = f"bypass-intraday:{site.id}:{aisle_group.id}:{day:%Y%m%d}"
    if cache.get(done_key):
        return False
    info = baseline_info(site.id, aisle_group.attached_leg_id, day)
    if info is None:
        return False
    baseline, _, baseline_from = info
    if baseline_from and day < baseline_from:
        return False
    threshold, how = bypass_threshold_for(site, baseline)
    if threshold is None or consumption < threshold:
        return False
    # Above the threshold: check the data before raising (a few queries, at
    # most every 10 minutes per aisle while it stays above).
    recheck_key = f"{done_key}:recheck"
    if cache.get(recheck_key):
        return False
    if meter_issue_on(site, aisle_group, day):
        cache.set(recheck_key, 1, 10 * 60)
        return False
    # The live total only triggers the check; the alarm is verified from the
    # hourly rows, incl. yesterday's (a copied daily row may hold a spike hour).
    counted, spikes = verified_day_total(site, aisle_group, day, baseline, stored_total=consumption)
    if counted < threshold:
        cache.set(recheck_key, 1, 10 * 60)
        return False
    now = now or datetime.now()
    spike_note = f" Not counted (spikes): {_spike_note(spikes)}." if spikes else ""
    stored = _record(
        site, aisle_group, day, BYPASSED, "Bypassed (No Saving) Alarm",
        f"Bypassed (during the day, {now:%H:%M}): consumption so far={counted:.2f}, "
        f"threshold={threshold:.2f} ({how}), baseline={baseline:.2f}.{spike_note}",
        [
            ["Consumption so far (kWh)", f"{counted:.2f} at {now:%H:%M}", True],
            ["Daily baseline (kWh)", f"{baseline:.2f}", False],
            ["Bypass threshold (kWh)", f"{threshold:.2f} ({how})", False],
            *([["Not counted (spikes)", _spike_note(spikes), False]] if spikes else []),
            ["Note", "Raised during the day: the day is not over yet", False],
        ],
        value=counted,
    )
    cache.set(done_key, 1, 26 * 60 * 60)
    return stored


def evaluate_days(site, aisle_group, days):
    """Re-evaluate complete past days after recovery rewrote them; returns stored titles.

    Origin: Ashu
    """
    from wareApp.models import DailySiteReading

    today = datetime.now().date()
    # Only recent days: a recovery covering weeks must not raise a burst of old alarms.
    oldest = today - timedelta(days=getattr(settings, "ALARM_REEVALUATE_DAYS", 7))
    past_days = sorted({day for day in days if oldest <= day < today})
    if not past_days or not getattr(aisle_group, "is_active", False):
        return []
    stored = []
    for reading in DailySiteReading.objects.filter(
        associated_Site=site, leg_id=aisle_group.attached_leg_id, reading_for__in=past_days
    ).order_by("reading_for"):
        stored += [f"{reading.reading_for} {title}" for title in evaluate_daily_alarms(site, aisle_group, reading)]
    return stored
