"""Lights of each aisle and the units they allow (Super_Admin only; decided 2026-12-02).

GET  /api/aisleLights/?site_id=114
     -> every aisle shown under the site with its light groups, hours, connected load,
        expected units per day and max possible units per day / hour, plus site totals.
POST /api/aisleLights/ {"site_id": 114, "aisle_id": 708,
                        "groups": [{"label": "Tube", "watt": 20, "count": 40},
                                   {"label": "Highbay", "watt": 200, "count": 10}]}
     -> replaces that aisle's light groups ([] removes them).
POST /api/aisleLights/ {"site_id": 114, "buffer_percent": 25}
     -> sets the buffer % (other loads on top of the lights) of the site and of the
        physical sites of its aisles (merged sites).
See wareApp/light_capacity.py for the calculation.
"""

import logging

from django.db import transaction
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from wareApp import light_capacity
from wareApp.baseline_setup import shown_aisles
from wareApp.models import AisleLight, Site

__all__ = ["AisleLightsApi"]

logger = logging.getLogger(__name__)

MAX_WATT = 5000
MAX_COUNT = 100000
MAX_GROUPS = 50
MAX_BUFFER_PERCENT = 500


def _site(site_id):
    """Site of a site_id parameter, or None.

    Origin: Ashu
    """
    try:
        return Site.objects.get(id=int(site_id))
    except (TypeError, ValueError, Site.DoesNotExist):
        return None


def _whole(value, field, low, high):
    """Whole number from the request between low and high; ValueError naming the field otherwise.

    Origin: Ashu
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.")
    if number != int(number) or not low <= number <= high:
        raise ValueError(f"{field} must be a whole number from {low} to {high}.")
    return int(number)


def parse_groups(raw):
    """``[(label, watt, count)]`` from the request's groups list; ValueError with a clear message.

    Origin: Ashu
    """
    if not isinstance(raw, list):
        raise ValueError("groups must be a list of {label, watt, count}.")
    if len(raw) > MAX_GROUPS:
        raise ValueError(f"At most {MAX_GROUPS} light groups per aisle.")
    groups = []
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Group {i} must be {{label, watt, count}}.")
        label = str(item.get("label") or "").strip()
        if len(label) > 50:
            raise ValueError(f"Group {i}: label is longer than 50 characters.")
        watt = _whole(item.get("watt"), f"Group {i}: watt", 1, MAX_WATT)
        count = _whole(item.get("count"), f"Group {i}: count", 1, MAX_COUNT)
        groups.append((label, watt, count))
    return groups


def _round(value):
    """Value rounded to 3 decimals, None stays None.

    Origin: Ashu
    """
    return None if value is None else round(value, 3)


class AisleLightsApi(APIView):
    """Light groups per aisle and the max possible units (see module docstring).

    Origin: Ashu
    """
    permission_classes = [IsAuthenticated]

    def _check(self, request):
        """Only Super Admin (user type 1) may read or change the lights.

        Origin: Ashu
        """
        if request.user.UserType != 1:
            raise PermissionDenied("Only Super_Admin users can see or change the lights.")

    def _payload(self, site):
        """Every aisle shown under the site with its lights and limits, plus site totals.

        Origin: Ashu
        """
        aisles = shown_aisles(site)
        groups = {}
        for g in AisleLight.objects.filter(aisle__in=aisles).order_by("aisle_id", "id"):
            groups.setdefault(g.aisle_id, []).append(g)
        rows = []
        totals = {"lights": 0, "connected_kw": 0.0, "expected_daily_kwh": 0.0, "max_daily_kwh": 0.0}
        for aisle in aisles:
            mine = groups.get(aisle.id, [])
            cap = light_capacity.capacity(
                aisle, site=aisle.site, groups=[(g.label, g.watt, g.count) for g in mine]
            )
            rows.append({
                "aisle_id": aisle.id,
                "leg_id": aisle.attached_leg_id,
                "aisle_name": aisle.aisleGroupName,
                "is_active": aisle.is_active,
                "data_site_id": aisle.site_id,
                "buffer_percent": cap.buffer_percent,
                "groups": [{"id": g.id, "label": g.label, "watt": g.watt, "count": g.count} for g in mine],
                **cap.as_dict(),
            })
            totals["lights"] += cap.lights
            totals["connected_kw"] += cap.connected_kw
            totals["expected_daily_kwh"] += cap.expected_daily_kwh or 0.0
            totals["max_daily_kwh"] += cap.max_daily_kwh or 0.0
        return {
            "status": 200,
            "site_id": site.id,
            "site_name": site.site_name,
            "buffer_percent": light_capacity.buffer_percent(site),
            "nl_operation_hours": site.nl_operation_hours,
            "aisles": rows,
            "totals": {key: _round(value) if key != "lights" else value for key, value in totals.items()},
        }

    def get(self, request):
        """GET /api/aisleLights/?site_id=. Response keys: status, site_id, site_name, buffer_percent,
        nl_operation_hours, aisles, totals.

        Origin: Ashu
        """
        self._check(request)
        site = _site(request.query_params.get("site_id"))
        if site is None:
            return Response({"status": 400, "msg": "Give a valid site_id."}, status=400)
        return Response(self._payload(site))

    def post(self, request):
        """POST /api/aisleLights/. Request fields: site_id and either aisle_id + groups, or
        buffer_percent. Response: the same as GET, with msg.

        Origin: Ashu
        """
        self._check(request)
        data = request.data
        site = _site(data.get("site_id"))
        if site is None:
            return Response({"status": 400, "msg": "Give a valid site_id."}, status=400)
        try:
            if "buffer_percent" in data:
                buffer = _whole(data.get("buffer_percent"), "buffer_percent", 0, MAX_BUFFER_PERCENT)
                site_ids = {site.id, *(a.site_id for a in shown_aisles(site))}
                Site.objects.filter(id__in=site_ids).update(light_buffer_percent=buffer)
                msg = f"Buffer set to {buffer}%."
                logger.info("Light buffer set: site=%s sites=%s buffer=%s user=%s",
                            site.id, sorted(site_ids), buffer, request.user.id)
            elif "aisle_id" in data:
                aisle = next((a for a in shown_aisles(site) if str(a.id) == str(data.get("aisle_id"))), None)
                if aisle is None:
                    return Response({"status": 400, "msg": "aisle_id is not an aisle of this site."}, status=400)
                groups = parse_groups(data.get("groups"))
                with transaction.atomic():
                    AisleLight.objects.filter(aisle=aisle).delete()
                    AisleLight.objects.bulk_create(
                        [AisleLight(aisle=aisle, label=label, watt=watt, count=count) for label, watt, count in groups]
                    )
                msg = f"Lights saved for {aisle.aisleGroupName}."
                logger.info("Aisle lights saved: site=%s aisle=%s groups=%s user=%s",
                            site.id, aisle.id, groups, request.user.id)
            else:
                return Response({"status": 400, "msg": "Give aisle_id with groups, or buffer_percent."}, status=400)
        except ValueError as error:
            return Response({"status": 400, "msg": str(error)}, status=400)
        return Response({**self._payload(Site.objects.get(id=site.id)), "msg": msg})
