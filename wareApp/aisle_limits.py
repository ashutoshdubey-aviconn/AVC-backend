"""Site and aisle values kept up to date automatically (decided with the user 2026-12-02).

1. ``Site.total_no_of_aisles`` = the number of aisles shown under the site (its own aisles and
   the ones merged into it, ``AisleGroup.virtual_siteID``); recounted whenever an aisle is saved,
   moved or deleted.

2. Consumption alarm limits worked out after going live. An aisle uses less than its baseline
   once our product runs (that is the saving), so its first days after the baseline date are its
   normal use:

   * normal_daily_kwh = average daily consumption of the aisle's first
     ``site.limits_sample_days`` (default 7) days from its baseline date
     (e.g. baseline 1 Nov -> 1-7 Nov), stored once all those days are complete;
   * High Consumption limit = normal x ``site.high_consumption_avg_percent`` % (default 150);
   * Bypassed stays "no saving": a day at or above the aisle's baseline (unchanged);
   * light buffer % of the site = just enough for every aisle with lights to stay under its max
     on those days, plus 10 points, at least 20 % (``site.light_buffer_manual`` keeps a typed one).

   Stored by the daily job ``store_alarm_limits`` (Celery beat) and on demand from the API.
   A value typed by hand (``AisleGroup.limits_manual``) is never overwritten. A new baseline
   (another baseline date) makes the job work them out again from its first days.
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
def sample_days(site):
    """Number of days averaged after the baseline date (site setting, kept within 5-7).

    Origin: Ashu
    """
    days = getattr(site, "limits_sample_days", None) or MAX_SAMPLE_DAYS
    return max(MIN_SAMPLE_DAYS, min(MAX_SAMPLE_DAYS, int(days)))


def high_percent(site):
    """High Consumption limit as % of the post-live average (site setting, default 150).

    Origin: Ashu
    """
    value = getattr(site, "high_consumption_avg_percent", None)
    return 150.0 if value is None else float(value)


def post_live_days(site, aisle, today=None):
    """``(baseline_from, [daily kWh of the first N days])`` of the aisle, or ``(baseline_from, None)``
    while those days are not all complete and stored. ``(None, None)`` without a baseline.

    Origin: Ashu
    """
    from wareApp.mqtt.services.baseline import baseline_info

    today = today or date.today()
    info = baseline_info(aisle.site_id, aisle.attached_leg_id, today)
    if info is None or info[2] is None:
        return None, None
    start = info[2]
    n = sample_days(site)
    last = start + timedelta(days=n - 1)
    if last >= today:
        return start, None
    values = dict(
        DailySiteReading.objects.filter(
            associated_Site_id=aisle.site_id, leg_id=aisle.attached_leg_id,
            reading_for__gte=start, reading_for__lte=last,
        ).values_list("reading_for", "unit_consumption")
    )
    days = [values.get(start + timedelta(days=i)) for i in range(n)]
    if any(v is None for v in days):
        return start, None
    return start, days


def store_for_site(site, today=None, force=False):
    """Work out and store the alarm limits of every aisle shown under ``site`` whose first days after
    its baseline date are complete, then the site's light buffer. ``force``: recalculate aisles
    already done (typed values stay). Returns a summary dict.

    Origin: Ashu
    """
    from wareApp import light_capacity

    summary = {"site_id": site.id, "stored": [], "waiting": [], "manual": [], "no_baseline": []}
    needs = []   # % buffer each aisle with lights needs on its sample days
    for aisle in AisleGroup.objects.filter(shown_aisles_q(site.id)).select_related("site"):
        data_site = aisle.site or site
        start, days = post_live_days(site, aisle, today)
        if start is None:
            summary["no_baseline"].append(aisle.aisleGroupName)
            continue
        if days is None:
            summary["waiting"].append(f"{aisle.aisleGroupName} (from {start:%d %b})")
            continue
        cap = light_capacity.capacity(aisle, site=data_site, day=start)
        if cap.expected_daily_kwh:
            needs.append(max(0.0, (max(days) / cap.expected_daily_kwh - 1) * 100))
        if aisle.limits_manual:
            summary["manual"].append(aisle.aisleGroupName)
            continue
        if aisle.limits_from == start and not force:
            continue
        normal = sum(days) / len(days)
        aisle.normal_daily_kwh = round(normal, 3)
        aisle.high_consumption_units = round(normal * high_percent(site) / 100, 3)
        aisle.limits_from = start
        aisle.save(update_fields=["normal_daily_kwh", "high_consumption_units", "limits_from"])
        summary["stored"].append(
            f"{aisle.aisleGroupName}: normal {normal:.2f}, high {aisle.high_consumption_units:.2f} kWh/day")
    if needs and not site.light_buffer_manual:
        buffer = max(BUFFER_MINIMUM, math.ceil(max(needs)) + BUFFER_MARGIN)
        site_ids = {site.id, *AisleGroup.objects.filter(shown_aisles_q(site.id)).values_list("site_id", flat=True)}
        Site.objects.filter(id__in=site_ids, light_buffer_manual=False).update(light_buffer_percent=buffer)
        summary["light_buffer_percent"] = buffer
    if summary["stored"] or "light_buffer_percent" in summary:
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
