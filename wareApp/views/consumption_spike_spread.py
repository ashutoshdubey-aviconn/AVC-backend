"""Consumption spike spread API (wareApp/consumption_spike_spread.py, docs/consumption/CONSUMPTION_SPIKE_SPREAD.md)."""

from datetime import datetime, time, timedelta

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from wareApp.utility import as_id
from wareApp import consumption_spike_spread
from wareApp.models import ConsumptionSpikeSpread, Site

__all__ = ["ConsumptionSpikeSpreadApi"]

HISTORY_MAX_DAYS = 92


def _spread_dict(s, now, detail=False):
    """A consumption spike spread as JSON for the history list (who, when, hours, kWh, undo state; hours in
    detail mode).

    Origin: Ashu
    """
    body = {
        "id": s.id, "leg_id": s.leg_id, "aisle_name": getattr(s.aisle_group, "aisleGroupName", ""),
        "spike_at": f"{s.spike_at:%Y/%m/%d %H:%M}", "original_kwh": round(s.original_kwh, 2),
        "gap_from": f"{s.gap_from:%Y/%m/%d %H:%M}", "hours": s.hours, "share_kwh": round(s.share_kwh, 3),
        "mode": s.mode, "applied_by": s.applied_by, "applied_at": f"{s.applied_at:%Y/%m/%d %H:%M}",
        "undone_at": f"{s.undone_at:%Y/%m/%d %H:%M}" if s.undone_at else None,
        "undo_until": f"{consumption_spike_spread.undo_until(s):%Y/%m/%d %H:%M}",
        "can_undo": consumption_spike_spread.can_undo(s, now),
        "empty_hours": sum(1 for h in s.hours_detail if h.get("kind") == consumption_spike_spread.EMPTY),
        "no_data_hours": sum(1 for h in s.hours_detail if h.get("kind") == consumption_spike_spread.NO_DATA),
    }
    if detail:
        body["hours_detail"] = s.hours_detail
    return body


def _applied_spreads(site, day, now):
    """Spreads of this site's spike hours on ``day`` that are not undone (Undo for 5 days).

    Origin: Ashu
    """
    rows = (
        ConsumptionSpikeSpread.objects.filter(site=site, spike_at__date=day, undone_at__isnull=True)
        .select_related("aisle_group").order_by("spike_at", "id")
    )
    return [_spread_dict(s, now) for s in rows]


def _history(site, data, now):
    """All spreads of the site whose spike hour is in [from, to] (newest first), with their hours.

    Origin: Ashu
    """
    to_day = consumption_spike_spread.parse_day(data.get("to") or now.date())
    from_day = consumption_spike_spread.parse_day(data.get("from") or (to_day - timedelta(days=30)))
    if from_day > to_day:
        raise consumption_spike_spread.SpreadError("from is after to")
    if (to_day - from_day).days > HISTORY_MAX_DAYS:
        raise consumption_spike_spread.SpreadError(f"history covers at most {HISTORY_MAX_DAYS} days")
    rows = (
        ConsumptionSpikeSpread.objects.filter(
            site=site, spike_at__gte=datetime.combine(from_day, time.min),
            spike_at__lt=datetime.combine(to_day + timedelta(days=1), time.min),
        ).select_related("aisle_group").order_by("-spike_at", "-id")
    )
    return {"status": 200, "site_id": site.id, "from": f"{from_day:%Y/%m/%d}", "to": f"{to_day:%Y/%m/%d}",
            "count": len(rows), "spreads": [_spread_dict(s, now, detail=True) for s in rows]}


class ConsumptionSpikeSpreadApi(APIView):
    """Preview / apply / undo / history of spreading spike hours over their gap (Super_Admin only).

    POST /api/consumptionSpikeSpread/
    {"site_id": 114, "day": "2026/11/16", "legs": ["692"], "apply": false}   # preview (default)
    {"site_id": 114, "day": "2026/11/16", "legs": ["692"], "apply": true}    # spread (manual)
    {"undo": 12}                                                            # undo spread 12 (5 days)
    {"site_id": 114, "history": true, "from": "2026/11/01", "to": "2026/11/20"}  # spreads, per hour

    Origin: Ashu
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        """POST /api/consumptionSpikeSpread/. Request fields: apply, day, history, legs, site_id, undo. Response
        keys: error, estimated_hours_removed, hours_reverted, status, undone.

        Origin: Ashu
        """
        if request.user.UserType != 1:
            raise PermissionDenied("Only Super_Admin users can spread spike hours.")
        data = request.data
        now = datetime.now()
        try:
            if data.get("undo"):
                spread = ConsumptionSpikeSpread.objects.filter(id=as_id(data.get("undo"))).first()
                if spread is None:
                    return Response({"status": 400, "error": "unknown spread id"}, status=400)
                reverted = consumption_spike_spread.undo(spread, request.user)
                return Response({"status": 200, "undone": spread.id, "hours_reverted": reverted,
                                 "estimated_hours_removed": reverted})
            site = Site.objects.filter(id=as_id(data.get("site_id"))).first()
            if site is None:
                return Response({"status": 400, "error": "unknown site_id"}, status=400)
            if str(data.get("history", "")).lower() in ("1", "true", "yes"):
                return Response(_history(site, data, now))
            not_spreadable, waiting = [], []
            items = consumption_spike_spread.plan(site, data.get("day"), data.get("legs"), not_spreadable, waiting)
            day = consumption_spike_spread.parse_day(data.get("day"))
            body = {"status": 200, "applied": False, "spike_hours": [preview for _, preview in items],
                    "waiting": waiting, "not_spreadable": not_spreadable,
                    "applied_spreads": _applied_spreads(site, day, now)}
            if str(data.get("apply", "")).lower() in ("1", "true", "yes"):
                if not items:
                    return Response({"status": 400, "error": "no spike hour to spread"}, status=400)
                done = consumption_spike_spread.apply(site, items, request.user, ConsumptionSpikeSpread.MANUAL)
                body["applied"] = True
                body["applied_spreads"] = _applied_spreads(site, day, now)
                body["spreads"] = [{"id": s.id, "leg_id": s.leg_id, "spike_at": f"{s.spike_at:%Y/%m/%d %H:%M}",
                                    "hours": s.hours, "share_kwh": round(s.share_kwh, 3), "mode": s.mode}
                                   for s in done]
        except consumption_spike_spread.SpreadError as error:
            return Response({"status": 400, "error": str(error)}, status=400)
        return Response(body)
