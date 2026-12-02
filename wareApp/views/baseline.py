"""Baseline history and baseline/saving data.

Merged sites (2026-11-26): the aisles of a site are those shown under it
(``AisleGroup.virtual_siteID``); each aisle's baselines and readings are read and
written on its physical site (``AisleGroup.site``), where the live code uses them.
"""

from datetime import datetime, timedelta

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from wareApp import baseline_setup
from wareApp.models import AisleGroup, DailySiteReading, Site, SiteBaseline
from wareApp.utility import as_id, entryExit, logger


def _one_per_name(aisles):
    """The first aisle of each name, sorted by name (what distinct("aisleGroupName") gave before).

    Origin: Ashu
    """
    first = {}
    for aisle in aisles:
        first.setdefault(aisle.aisleGroupName, aisle)
    return [first[name] for name in sorted(first)]


class BaselineHistory(APIView):
    """API view for /api/baselineHistory/ (POST; Login required (default)). Reads AisleGroup,
    SiteBaseline. Takes site_id. Returns Data, Dates, result.

    Origin: Ashu (changed from main)
    """
    @entryExit
    def post(self, request):
        """POST /api/baselineHistory/. Request fields: site_id. Response keys: Data, Dates, result.

        Origin: Ashu (changed from main)
        """
        data = request.data
        logger.debug("%s %s", "baseline history data", data)
        site_id = data.get("site_id", "")
        dataList = []
        dateList = []
        # (physical site, leg, name): aisles shown under this site, then baseline legs of this site
        # that have no aisle at all (shown by leg id, as before).
        series = [(a.site_id, str(a.attached_leg_id), a.aisleGroupName) for a in baseline_setup.shown_aisles(site_id)]
        known = {str(leg) for leg in AisleGroup.objects.filter(site=site_id).values_list("attached_leg_id", flat=True)}
        series += [
            (int(site_id), leg, leg)
            for leg in SiteBaseline.objects.filter(associated_site_id=site_id)
            .values_list("leg_id", flat=True).distinct().order_by("leg_id")
            if str(leg) not in known
        ]
        for data_site_id, leg_id, name in series:
            data = []
            for j in SiteBaseline.objects.filter(
                associated_site_id=data_site_id, leg_id=leg_id
            ).order_by("baseline_from"):
                baseline_value = j.baseline_value
                baseline_from = j.baseline_from
                baseline_from = datetime.strftime(baseline_from, "%Y/%m/%d")
                dateList.append(baseline_from)
                data.append(round(baseline_value, 2))
            if data:
                dataList.append({"name": name, "data": data})
        logger.debug("%s %s", "dataList", dataList)
        logger.debug("%s %s", "dateList", list(set(dateList)))
        return Response({"result": 1, "Data": dataList, "Dates": dateList})


class BaselineData(APIView):
    """API view for /api/fetchBaseline/ (POST; Login required (default)). Reads AisleGroup,
    DailySiteReading. Takes date, site_id. Returns data, result.

    Origin: Ashu (changed from main)
    """
    @entryExit
    def post(self, request):
        """POST /api/fetchBaseline/. Request fields: date, site_id. Response keys: data, result.

        Origin: Ashu (changed from main)
        """
        data = request.data
        logger.debug("%s %s", "data", data)
        site_id = data.get("site_id", "")
        date = data.get("date", "")
        date = datetime.strptime(date, "%Y/%m/%d")
        DataList = []
        logger.debug("%s", "above all leg")
        all_leg = _one_per_name(baseline_setup.shown_aisles(site_id))
        logger.debug("%s %s", "all leg data :", all_leg)
        for i in all_leg:
            logger.debug("%s %s", "leg is", i)
            aisle_info = i
            current_consumption = DailySiteReading.objects.filter(
                associated_Site=i.site_id, leg_id=i.attached_leg_id, reading_for=date
            )
            logger.debug("%s %s", "current consumption data: ", current_consumption)
            consumption = 0.0
            if current_consumption.exists():
                consumption += current_consumption[0].unit_consumption
            logger.debug("%s %s", "consumption", consumption)
            data = {
                "aisle_name": aisle_info.aisleGroupName,
                "total_lights": aisle_info.total_lights,
                "expected_consumption": aisle_info.expected_consumption,
                "current_consumption": round(consumption, 2),
            }
            DataList.append(data)
        return Response({"result": 1, "data": DataList})


class SavingBaselineData(APIView):
    """API view for /api/saveBaseline/ (POST; Login required (default)). Saves to DailySiteReading,
    SiteBaseline. Reads AisleGroup, Site. Takes baselineValue, date, legId, siteId. Returns msg,
    result.

    Origin: Ashu (changed from main)
    """
    @entryExit
    def post(self, request):
        """POST /api/saveBaseline/. Request fields: baselineValue, date, legId, siteId. Response keys:
        msg, result.

        Origin: Ashu (changed from main)
        """
        data = request.data
        logger.debug("%s %s", "data of saving baseline", data)
        site_id = data.get("siteId", "")
        leg_id = data.get("legId", "")
        baseline_value = data.get("baselineValue", "")
        date = data.get("date", "")
        date = datetime.strptime(date, "%Y/%m/%d")
        display_site_id = site_id
        aisle = next((a for a in baseline_setup.shown_aisles(display_site_id) if a.aisleGroupName == leg_id), None)
        if aisle is None:
            return Response({"result": 0, "msg": "unknown aisle for this site"}, status=400)
        logger.debug("%s %s", "aisle group is:", aisle)
        # Baselines and readings live on the aisle's physical site (merged sites).
        site = aisle.site
        site_id = site.id
        logger.debug("%s %s", "site instance", site)
        baseline_data = SiteBaseline.objects.filter(
            associated_site_id=site_id, aisle_group=aisle
        )
        logger.debug("%s %s", "baseline data", baseline_data)
        if baseline_data.exists():
            change_date = date - timedelta(days=1)
            update_field = SiteBaseline.objects.filter(
                associated_site_id=site, aisle_group=aisle
            ).order_by("-baseline_from")[0]
            logger.debug("%s %s", "$$$$$, ", update_field.baseline_from)
            logger.debug("%s %s", "date", date)
            logger.debug("%s %s", "######", update_field)
            if update_field.baseline_from == date.date():
                logger.debug("%s", "inside if ")
                update_field.baseline_value = baseline_value
                logger.debug("%s %s", "@@@@@@@ ", update_field)
                update_field.save()
            else:
                logger.debug("%s", "inside else")
                update_field.baseline_to = change_date
                update_field.save()
                logger.debug("%s %s", "updated field :", update_field)
                baseline = SiteBaseline.objects.create(
                    associated_site_id=site,
                    aisle_group=aisle,
                    leg_id=baseline_data[0].leg_id,
                    baseline_value=baseline_value,
                    baseline_from=date.date(),
                )
                logger.debug("%s %s", "baseline value created :", baseline)
            current_consumption = DailySiteReading.objects.filter(
                associated_Site=site_id,
                leg_id=baseline_data[0].leg_id,
                reading_for=date.date(),
            ).update(daily_baseline_value=baseline_value)

            logger.debug(
                "%s %s", "daily table unit consumption updated", current_consumption
            )
            aisle_group = [
                a for a in _one_per_name(baseline_setup.shown_aisles(display_site_id)) if a.aisleGroupName != leg_id
            ]
            logger.debug("%s %s", "all aisle groups", aisle_group)
            for i in aisle_group:
                b = SiteBaseline.objects.filter(
                    associated_site_id=i.site_id, leg_id=i.id
                ).order_by("-baseline_from").first()
                if b is None:  # aisle without a baseline yet: nothing to carry over (crashed before)
                    continue
                if b.baseline_from != date.date():
                    previous_baseline_value = b.baseline_value
                    b.baseline_to = change_date
                    b.save()
                    new_entry = SiteBaseline.objects.create(
                        associated_site_id=i.site,
                        leg_id=i.id,
                        aisle_group=i,
                        baseline_value=previous_baseline_value,
                        baseline_from=date,
                    )
                    logger.debug("%s %s", "new entry is", new_entry)
                else:
                    pass
        else:
            logger.debug("%s", "baseline going to saved")
            baseline = SiteBaseline.objects.create(
                associated_site_id=site,
                aisle_group=aisle,
                leg_id=aisle.attached_leg_id,
                baseline_value=baseline_value,
                baseline_from=date,
            )
            logger.debug("%s %s", "baseline value created :", baseline)
            # First baseline of this aisle: baseline_data is empty here (it was
            # read as baseline_data[0] and crashed, fixed 2026-11-05).
            current_consumption = DailySiteReading.objects.filter(
                associated_Site=site_id,
                leg_id=aisle.attached_leg_id,
                reading_for=date,
            ).update(daily_baseline_value=baseline_value)
            # current_consumption.unit_consumption = baseline_value
            # current_consumption.save()
            logger.debug(
                "%s %s", "daily table unit consumption updated", current_consumption
            )
        return Response({"result": 1, "msg": "baseline value set"})


class AisleLevelBaseline(APIView):
    """API view, not wired to any URL (POST; Login required (default)). Reads DailySiteReading, Site.
    Takes from_date, site_id, till_date. Returns Data, Dates, result.

    Origin: main (unchanged)
    """
    @entryExit
    def post(self, request):
        """POST (view not wired to any URL). Request fields: from_date, site_id, till_date. Response
        keys: Data, Dates, result.

        Origin: main (unchanged)
        """
        data = request.data
        site_id = data.get("site_id", "")
        site = Site.objects.get(id=site_id)
        from_date = data.get("from_date", "")
        till_date = data.get("till_date", "")
        fromDate = datetime.strptime(from_date, "%Y/%m/%d")
        tillDate = datetime.strptime(till_date, "%Y/%m/%d")
        currentDate = datetime.now()
        dateList = []
        dataList = []
        if tillDate.month == currentDate.month:
            all_leg_id = DailySiteReading.objects.distinct("leg_id").filter(
                associated_Site=site
            )
            for leg in all_leg_id:
                baseline = []
                dateList = []
                for i in range(30):
                    date = currentDate - timedelta(days=29 - i)
                    dateList.append(date.date())
                    daily = DailySiteReading.objects.filter(
                        associated_Site=site, leg_id=leg, reading_for=date
                    )
                    baseline_value = 0.0
                    if daily.exists():
                        for j in daily:
                            baseline_value += j.baseline_value
                    baseline.append(baseline_value)
                dataList.append(
                    {"name": leg.leg_id, "data": baseline, "type": "column"}
                )
        else:
            total_days = (tillDate.day - fromDate.day) + 1
            all_leg_id = DailySiteReading.objects.distinct("leg_id").filter(
                associated_Site=site
            )
            for leg in all_leg_id:
                baseline = []
                dateList = []
                for i in range(0, total_days):
                    date = currentDate - timedelta(days=i)
                    dateList.append(date.date())
                    daily = DailySiteReading.objects.filter(
                        associated_Site=site, leg_id=leg, reading_for=date
                    )
                    baseline_value = 0.0
                    if daily.exists():
                        for j in daily:
                            baseline_value += j.baseline_value
                    baseline.append(baseline_value)
                dataList.append(
                    {"name": leg.leg_id, "data": baseline, "type": "column"}
                )
        return Response({"result": 1, "Dates": dateList, "Data": dataList})


class BaselineSetup(APIView):
    """Automatic baseline setup of a site: preview, then apply (Super_Admin only).

    POST /api/baselineSetup/
    {"site_id": 198, "sample_from": "2026/10/29", "sample_to": "2026/10/31",
     "effective_from": "2026/11/01",              # optional: day after sample_to
     "legs": ["1268", ...],                         # optional: all aisles of the site
     "overrides": {"1273": 45.0},                   # optional: baseline per leg
     "site_manager": {"name": .., "contact": .., "email": ..},   # optional
     "operation_hours": {"hours": 12, "start": "08:00", "end": "20:00"},  # optional: site NL hours
     "lights": {"1273": [{"label": "Tube", "watt": 20, "count": 40}]},   # optional: light groups per leg
     "light_buffer_percent": 20,                    # optional: buffer for other loads on top of the lights
     "site_visible": true,                          # optional: customer users see the site (Site.is_visible)
     "live_date": "2026/11/01",                     # optional: saving counted from it (Site.live_date)
     "apply": false}                                # false = preview (default)

    See wareApp/baseline_setup.py and docs/consumption/BASELINE_SETUP.md.

    Origin: Ashu
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        """POST /api/baselineSetup/. Request fields: apply, effective_from, legs, operation_hours,
        overrides, sample_from, sample_to, site_id, site_manager. Response keys: error, status.

        Origin: Ashu
        """
        if request.user.UserType != 1:
            raise PermissionDenied("Only Super_Admin users can set baselines.")
        data = request.data
        site = Site.objects.filter(id=as_id(data.get("site_id"))).first()
        if site is None:
            return Response({"status": 400, "error": "unknown site_id"}, status=400)
        try:
            the_plan = baseline_setup.plan(
                site, data.get("sample_from"), data.get("sample_to"), data.get("effective_from"),
                data.get("legs"), data.get("overrides"), operation_hours=data.get("operation_hours"),
                lights=data.get("lights"), light_buffer_percent=data.get("light_buffer_percent"),
                site_visible=data.get("site_visible"), live_date=data.get("live_date"),
            )
            body = {"status": 200, "applied": False, "plan": the_plan.as_dict()}
            if str(data.get("apply", "")).lower() in ("1", "true", "yes"):
                body["result"] = baseline_setup.apply(site, the_plan, data.get("site_manager"), request.user)
                body["applied"] = True
        except (baseline_setup.BaselineSetupError, TypeError, ValueError) as error:
            return Response({"status": 400, "error": str(error)}, status=400)
        return Response(body)
