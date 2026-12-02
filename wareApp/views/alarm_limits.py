"""Consumption alarm limits of a site's aisles, worked out after going live (Super_Admin only;
decided 2026-12-02, rule changed 2026-12-03; see wareApp/aisle_limits.py).

GET  /api/alarmLimits/?site_id=200
     -> site settings (days averaged, gap %, light buffer and whether it was typed) and every aisle
        shown under the site: baseline and its date, which days give its normal ("first" days after
        a new baseline or the "recent" days), the days averaged, normal use, High limit (normal +
        gap % of (baseline - normal)), Bypassed limit (= baseline), whether it was typed, its state.
POST /api/alarmLimits/ with site_id and one of:
     {"settings": {"limits_sample_days": 7, "high_consumption_gap_percent": 50}}
     {"aisle_id": 1259, "high_consumption_units": 320}   typed limit (kept by the daily job)
     {"aisle_id": 1259, "auto": true}                     back to the worked-out limit
     {"light_buffer_auto": true}                          the daily job sets the buffer again
     {"recalculate": true}                                work out every aisle now (typed ones stay)
"""

import logging
from datetime import date

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from wareApp import aisle_limits, light_capacity
from wareApp.models import AisleGroup, Site

__all__ = ["AlarmLimitsApi"]

logger = logging.getLogger(__name__)


def _site(site_id):
    """Site of a site_id parameter, or None.

    Origin: Ashu
    """
    try:
        return Site.objects.get(id=int(site_id))
    except (TypeError, ValueError, Site.DoesNotExist):
        return None


def _number(value, field, low, high):
    """Number from the request between low and high; ValueError naming the field otherwise.

    Origin: Ashu
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.")
    if not low <= number <= high:
        raise ValueError(f"{field} must be from {low:g} to {high:g}.")
    return number


def _round(value):
    """Value rounded to 2 decimals, None stays None.

    Origin: Ashu
    """
    return None if value is None else round(value, 2)


class AlarmLimitsApi(APIView):
    """Alarm limits per aisle after going live (see module docstring).

    Origin: Ashu
    """
    permission_classes = [IsAuthenticated]

    def _check(self, request):
        """Only Super Admin (user type 1).

        Origin: Ashu
        """
        if request.user.UserType != 1:
            raise PermissionDenied("Only Super_Admin users can see or change the alarm limits.")

    def _payload(self, site):
        """Site settings and one row per aisle shown under the site.

        Origin: Ashu
        """
        today = date.today()
        n = aisle_limits.sample_days(site)
        rows = []
        for aisle in AisleGroup.objects.filter(aisle_limits.shown_aisles_q(site.id)).select_related("site").order_by("id"):
            window = aisle_limits.normal_days(site, aisle, today)
            baseline = window["baseline"] if window else None
            start = window["baseline_from"] if window else None
            same = (window is not None and aisle.limits_baseline is not None
                    and abs(aisle.limits_baseline - baseline) < 1e-9)
            if window is None:
                state = "no baseline"
            elif aisle.limits_manual:
                state = "typed"
            elif same and aisle.high_consumption_units is not None:
                state = "worked out"
            elif window["waiting_until"]:
                state = f"waiting until {window['waiting_until']:%d %b}"
            elif window["days"] is None:
                state = f"waiting for {n} days with data"
            else:
                state = "not worked out yet"
            rows.append({
                "aisle_id": aisle.id,
                "leg_id": aisle.attached_leg_id,
                "aisle_name": aisle.aisleGroupName,
                "is_active": aisle.is_active,
                "baseline": _round(baseline),
                "baseline_from": None if start is None else f"{start:%Y/%m/%d}",
                "normal_from": None if aisle.limits_from is None else f"{aisle.limits_from:%Y/%m/%d}",
                "normal_to": None if aisle.limits_to is None else f"{aisle.limits_to:%Y/%m/%d}",
                "normal_days": None if window is None else window["mode"],
                "normal_daily_kwh": _round(aisle.normal_daily_kwh),
                "high_consumption_units": _round(aisle.high_consumption_units),
                "bypass_units": _round(baseline),
                "limits_manual": aisle.limits_manual,
                "state": state,
            })
        return {
            "status": 200,
            "site_id": site.id,
            "site_name": site.site_name,
            "settings": {
                "limits_sample_days": n,
                "high_consumption_gap_percent": aisle_limits.gap_percent(site),
                "light_buffer_percent": light_capacity.buffer_percent(site),
                "light_buffer_manual": bool(site.light_buffer_manual),
            },
            "aisles": rows,
        }

    def get(self, request):
        """GET /api/alarmLimits/?site_id=. Response: status, site_id, site_name, settings, aisles.

        Origin: Ashu
        """
        self._check(request)
        site = _site(request.query_params.get("site_id"))
        if site is None:
            return Response({"status": 400, "msg": "Give a valid site_id."}, status=400)
        return Response(self._payload(site))

    def post(self, request):
        """POST /api/alarmLimits/ (see module docstring). Response: the same as GET, with msg.

        Origin: Ashu
        """
        self._check(request)
        data = request.data
        site = _site(data.get("site_id"))
        if site is None:
            return Response({"status": 400, "msg": "Give a valid site_id."}, status=400)
        try:
            msg = self._change(site, data)
        except ValueError as error:
            return Response({"status": 400, "msg": str(error)}, status=400)
        logger.info("Alarm limits changed: site=%s user=%s request=%s -> %s",
                    site.id, request.user.id, dict(data), msg)
        return Response({**self._payload(Site.objects.get(id=site.id)), "msg": msg})

    def _change(self, site, data):
        """Apply one change from the request; returns the message shown.

        Origin: Ashu
        """
        if "settings" in data:
            settings = data.get("settings") or {}
            if not isinstance(settings, dict):
                raise ValueError("settings must be {limits_sample_days, high_consumption_gap_percent}.")
            fields = {}
            if "limits_sample_days" in settings:
                days = _number(settings["limits_sample_days"], "limits_sample_days",
                               aisle_limits.MIN_SAMPLE_DAYS, aisle_limits.MAX_SAMPLE_DAYS)
                if days != int(days):
                    raise ValueError("limits_sample_days must be a whole number.")
                fields["limits_sample_days"] = int(days)
            if "high_consumption_gap_percent" in settings:
                fields["high_consumption_gap_percent"] = _number(
                    settings["high_consumption_gap_percent"], "high_consumption_gap_percent", 0, 100)
            if not fields:
                raise ValueError("Nothing to change in settings.")
            Site.objects.filter(id=site.id).update(**fields)
            # Worked-out limits follow the new settings; typed ones stay.
            aisle_limits.store_for_site(Site.objects.get(id=site.id), force=True)
            return "Settings saved; limits worked out again."
        if "aisle_id" in data:
            aisle = AisleGroup.objects.filter(aisle_limits.shown_aisles_q(site.id), id=data.get("aisle_id")).first()
            if aisle is None:
                raise ValueError("aisle_id is not an aisle of this site.")
            if data.get("auto"):
                AisleGroup.objects.filter(id=aisle.id).update(limits_manual=False, limits_baseline=None)
                aisle_limits.store_for_site(site, force=False)
                return f"{aisle.aisleGroupName}: limit worked out automatically again."
            units = _number(data.get("high_consumption_units"), "high_consumption_units", 0.01, 1_000_000)
            AisleGroup.objects.filter(id=aisle.id).update(high_consumption_units=round(units, 3), limits_manual=True)
            return f"{aisle.aisleGroupName}: High Consumption limit set to {units:g} kWh/day (typed)."
        if data.get("light_buffer_auto"):
            Site.objects.filter(id=site.id).update(light_buffer_manual=False)
            aisle_limits.store_for_site(Site.objects.get(id=site.id), force=False)
            return "Light buffer worked out automatically again."
        if data.get("recalculate"):
            summary = aisle_limits.store_for_site(site, force=True)
            return (f"Worked out {len(summary['stored'])} aisle(s); waiting for {len(summary['waiting'])}; "
                    f"typed {len(summary['manual'])}.")
        raise ValueError("Give settings, aisle_id, light_buffer_auto or recalculate.")
