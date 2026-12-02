"""Site and aisle values kept up to date automatically (decided with the user 2026-12-02).

1. ``Site.total_no_of_aisles`` = the number of aisles shown under the site (its own aisles and
   the ones merged into it, ``AisleGroup.virtual_siteID``); recounted whenever an aisle is saved,
   moved or deleted.

2. Consumption alarm limits (decided 2026-12-02, rule changed 2026-12-03). An aisle uses less
   than its baseline once our product runs (that is the saving); its normal use is the average of
   ``site.limits_sample_days`` (default 7) days:

   * a new baseline (baseline date within the last FRESH_BASELINE_DAYS): the first days with use
     from the baseline date (e.g. baseline 1 Nov -> 1-7 Nov; a 0 day is skipped and 8 Nov taken);
   * an older one: the last days with use (within RECENT_LOOKBACK_DAYS; 5 or 6 are enough when
     there are not 7), worked out again every RECALC_EVERY_DAYS days;
   * days with 0 kWh never count (user decision 2026-12-03: they pull the average down);
   * High Consumption limit = normal + ``site.high_consumption_gap_percent`` % (default 50) of
     (baseline - normal). Example: baseline 100, normal 30 -> 30 + 50 % x 70 = 65. A normal at or
     above the baseline gives the baseline;
   * an aisle without a normal yet keeps the old rule (baseline x 75 %, consumption_alarms.py);
   * Bypassed stays "no saving": a day at or above the aisle's baseline (unchanged);
   * light buffer % of the site = just enough for every aisle with lights to stay under its max
     on those days, plus 10 points, at least 20 % (``site.light_buffer_manual`` keeps a typed one).

   Stored by the job ``store_alarm_limits`` (Celery beat) and on demand from the API. A value typed
   by hand (``AisleGroup.limits_manual``) is never overwritten. A new baseline clears the old
   worked-out limit until its own first days are complete.

   History: 2 Dec the limit was normal x 150 % from the first days after the baseline date, also
   for baselines years old; it raised 38 High alarms on 2 Dec (32 false) and was paused 3 Dec.
"""

import logging
import math
from datetime import date, timedelta

from django.db.models import Q
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from wareApp.models import AisleGroup, DailySiteReading, Site

logger = logging.getLogger(__name__)

MIN_SAMPLE_DAYS = 5
MAX_SAMPLE_DAYS = 7
BUFFER_MARGIN = 10      # points on top of what the sample days need
BUFFER_MINIMUM = 20     # never below this when worked out


# ---------------------------------------------------------------- 1. aisle count
def shown_aisles_q(site_id):
    """Aisles shown under a site: merged into it, or its own without a display site.

    Origin: Ashu
    """
    return Q(virtual_siteID_id=site_id) | Q(virtual_siteID__isnull=True, site_id=site_id)


def refresh_aisle_counts(site_ids):
    """Set total_no_of_aisles of these sites to the number of aisles shown under each.

    Origin: Ashu
    """
    for site_id in {s for s in site_ids if s}:
        count = AisleGroup.objects.filter(shown_aisles_q(site_id)).count()
        Site.objects.filter(id=site_id).exclude(total_no_of_aisles=count).update(total_no_of_aisles=count)


@receiver(pre_save, sender=AisleGroup)
def _remember_old_sites(sender, instance, **kwargs):
    """Keep the aisle's previous sites, so moving it recounts the site it left too.

    Origin: Ashu
    """
    if instance.pk:
        old = AisleGroup.objects.filter(pk=instance.pk).values("site_id", "virtual_siteID_id").first()
        instance._old_site_ids = tuple(old.values()) if old else ()


@receiver([post_save, post_delete], sender=AisleGroup)
def _recount_aisles(sender, instance, **kwargs):
    """Recount the aisles of every site this aisle belongs (or belonged) to.

    Origin: Ashu
    """
    refresh_aisle_counts({instance.site_id, instance.virtual_siteID_id, *getattr(instance, "_old_site_ids", ())})


# ---------------------------------------------------------------- 2. alarm limits
FRESH_BASELINE_DAYS = 30     # a baseline this recent uses its first days after the baseline date
RECENT_LOOKBACK_DAYS = 30    # an older one: the last days with data within this many days
RECALC_EVERY_DAYS = 7        # ... worked out again this often
DEFAULT_GAP_PERCENT = 50.0


def sample_days(site):
    """Number of days averaged (site setting, kept within 5-7).

    Origin: Ashu
    """
    days = getattr(site, "limits_sample_days", None) or MAX_SAMPLE_DAYS
    return max(MIN_SAMPLE_DAYS, min(MAX_SAMPLE_DAYS, int(days)))


def gap_percent(site):
    """Share of the gap between normal and baseline added to the normal for the High limit (site
    setting, default 50).

    Origin: Ashu
    """
    value = getattr(site, "high_consumption_gap_percent", None)
    return DEFAULT_GAP_PERCENT if value is None else float(value)


def high_limit(normal, baseline, percent):
    """High Consumption limit: normal + percent % of (baseline - normal); the baseline when the normal
    is at or above it.

    Origin: Ashu
    """
    if baseline is None or normal >= baseline:
        return baseline
    return normal + percent / 100 * (baseline - normal)


def normal_days(site, aisle, today=None):
    """Days that give the aisle's normal use. Returns a dict: ``baseline``, ``baseline_from``,
    ``mode`` ("first" or "recent"), ``days`` ([(date, kWh)] or None while not enough data) and
    ``waiting_until`` (first mode). None without a baseline.

    Only days with use (kWh > 0) count (user decision 2026-12-03): a 0 day (gateway or server
    off) would pull the average down, so it is skipped and the next day after it (new baseline)
    or the one before it (older baseline) is taken instead. An older baseline with only 5 or 6
    such days in the lookback uses those (5-7 day average); fewer: no normal (old 75 % rule).

    Origin: Ashu
    """
    from wareApp.mqtt.services.baseline import baseline_info

    today = today or date.today()
    info = baseline_info(aisle.site_id, aisle.attached_leg_id, today)
    if info is None or info[2] is None:
        return None
    baseline, _, start = info
    n = sample_days(site)
    rows = DailySiteReading.objects.filter(
        associated_Site_id=aisle.site_id, leg_id=aisle.attached_leg_id, unit_consumption__gt=0,
    )
    result = {"baseline": baseline, "baseline_from": start, "days": None, "waiting_until": None}
    if start >= today - timedelta(days=FRESH_BASELINE_DAYS):
        result["mode"] = "first"
        if start + timedelta(days=n - 1) >= today:
            result["waiting_until"] = start + timedelta(days=n)
            return result
        days = list(rows.filter(reading_for__gte=start, reading_for__lt=today)
                    .order_by("reading_for").values_list("reading_for", "unit_consumption")[:n])
        if len(days) == n:
            result["days"] = days
        return result
    result["mode"] = "recent"
    days = list(rows.filter(reading_for__lt=today, reading_for__gte=today - timedelta(days=RECENT_LOOKBACK_DAYS))
                .order_by("-reading_for").values_list("reading_for", "unit_consumption")[:n])
    if len(days) >= MIN_SAMPLE_DAYS:
        result["days"] = sorted(days)
    return result


def _clear(aisle):
    """Remove a worked-out limit (the aisle uses the old rule until a new one is stored).

    Origin: Ashu
    """
    AisleGroup.objects.filter(id=aisle.id).update(
        normal_daily_kwh=None, high_consumption_units=None, limits_from=None, limits_to=None, limits_baseline=None)


def store_for_site(site, today=None, force=False):
    """Work out and store the alarm limits of every aisle shown under ``site`` (see module docstring),
    then the site's light buffer. ``force``: recalculate aisles already done (typed values stay).
    Returns a summary dict.

    Origin: Ashu
    """
    from wareApp import light_capacity

    today = today or date.today()
    summary = {"site_id": site.id, "stored": [], "waiting": [], "manual": [], "no_baseline": [], "cleared": []}
    needs = []   # % buffer each aisle with lights needs on its sample days
    percent = gap_percent(site)
    for aisle in AisleGroup.objects.filter(shown_aisles_q(site.id)).select_related("site"):
        data_site = aisle.site or site
        window = normal_days(site, aisle, today)
        if window is None:
            summary["no_baseline"].append(aisle.aisleGroupName)
            continue
        baseline, days = window["baseline"], window["days"]
        if days is None:
            # A worked-out limit from another baseline does not fit the new one: back to the old rule.
            if not aisle.limits_manual and aisle.high_consumption_units is not None and (
                    aisle.limits_baseline != baseline or (aisle.limits_from or date.min) < window["baseline_from"]
                    and window["mode"] == "first"):
                _clear(aisle)
                summary["cleared"].append(aisle.aisleGroupName)
            summary["waiting"].append(aisle.aisleGroupName)
            continue
        kwh = [v for _, v in days]
        cap = light_capacity.capacity(aisle, site=data_site, day=days[0][0])
        if cap.expected_daily_kwh:
            needs.append(max(0.0, (max(kwh) / cap.expected_daily_kwh - 1) * 100))
        if aisle.limits_manual:
            summary["manual"].append(aisle.aisleGroupName)
            continue
        same_baseline = aisle.limits_baseline is not None and abs(aisle.limits_baseline - baseline) < 1e-9
        if not force and same_baseline and aisle.high_consumption_units is not None and (
                (window["mode"] == "first" and aisle.limits_from == days[0][0])
                or (window["mode"] == "recent" and aisle.limits_to
                    and aisle.limits_to >= today - timedelta(days=RECALC_EVERY_DAYS))):
            continue
        normal = sum(kwh) / len(kwh)
        limit = high_limit(normal, baseline, percent)
        AisleGroup.objects.filter(id=aisle.id).update(
            normal_daily_kwh=round(normal, 3), high_consumption_units=round(limit, 3),
            limits_from=days[0][0], limits_to=days[-1][0], limits_baseline=baseline)
        summary["stored"].append(
            f"{aisle.aisleGroupName}: normal {normal:.2f}, baseline {baseline:.2f}, high {limit:.2f} kWh/day")
    if needs and not site.light_buffer_manual:
        buffer = max(BUFFER_MINIMUM, math.ceil(max(needs)) + BUFFER_MARGIN)
        site_ids = {site.id, *AisleGroup.objects.filter(shown_aisles_q(site.id)).values_list("site_id", flat=True)}
        Site.objects.filter(id__in=site_ids, light_buffer_manual=False).update(light_buffer_percent=buffer)
        summary["light_buffer_percent"] = buffer
    if summary["stored"] or summary["cleared"] or "light_buffer_percent" in summary:
        logger.info("Alarm limits stored: %s", summary)
    return summary


def store_all(today=None):
    """Daily job: every live site. Returns the number of aisles stored.

    Origin: Ashu
    """
    stored = 0
    for site in Site.objects.filter(is_live=True):
        try:
            stored += len(store_for_site(site, today)["stored"])
        except Exception:
            logger.exception("Alarm limits failed for site %s", site.id)
    return stored
