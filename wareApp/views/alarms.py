"""Alarm lists and consumption alarms."""

from datetime import datetime

from django.db.models import Min, Sum
from rest_framework.response import Response
from rest_framework.views import APIView

from wareApp.utility import as_id, bad_request
from wareApp.models import AlarmNotifications
from wareApp.serializers import AlarmListSerializer


class AlarmsList(APIView):
    """Alarm summary of one site: active alarms only (decided 2026-11-02).

    Response keys unchanged; counts are occurrences of the alarms that are
    still happening (closed alarms are not shown, see alarm_closer), except
    active_alarms: the number of open alarms.

    Origin: Ashu (changed from main)
    """

    def post(self, request):
        """POST /api/alarmList/. Request fields: siteId. Response keys: active_alarms, data,
        high_priority, medium_priority, status, total_alarm.

        Origin: Ashu (changed from main)
        """
        site = as_id(request.data.get("siteId"))
        if site is None:
            return bad_request("Give a valid siteId.")
        alarms = AlarmNotifications.objects.filter(site_id=site, is_active=True)

        def total(queryset):
            """Total alarm occurrences of a queryset (repeats counted).

            Origin: Ashu
            """
            return queryset.aggregate(n=Sum("occurrences"))["n"] or 0

        data = []
        per_type = (
            alarms.values("Alarm_type")
            .annotate(count=Sum("occurrences"), priority=Min("Alarm_priority"))
            .order_by("Alarm_type")
        )
        labels = dict(AlarmNotifications.alarm_priorities)
        names = dict(AlarmNotifications.alarm_type)
        for row in per_type:
            data.append(
                {
                    "name": names.get(row["Alarm_type"], str(row["Alarm_type"])),
                    "count": row["count"] or 0,
                    "priority": labels.get(row["priority"], ""),
                    "alarm_type": row["Alarm_type"],
                }
            )
        return Response(
            {
                "status": 200,
                "total_alarm": total(alarms),
                "high_priority": total(alarms.filter(Alarm_priority=AlarmNotifications.PRIORITY_HIGH)),
                "medium_priority": total(alarms.filter(Alarm_priority=AlarmNotifications.PRIORITY_MEDIUM)),
                # Open alarms (rows); total_alarm adds their repeats (occurrences).
                # Was the same sum as total_alarm until 2026-11-17.
                "active_alarms": alarms.count(),
                "data": data,
            }
        )


class AlarmsListDetail(APIView):
    """Active alarms of one site and type, newest first (same JSON keys as before).

    Origin: Ashu (changed from main)
    """

    def post(self, request):
        """POST /api/alarmListDetail/. Request fields: alarm_type, siteId. Response keys: data, msg,
        status.

        Origin: Ashu (changed from main)
        """
        data = request.data
        try:
            alarms = AlarmNotifications.objects.filter(
                site_id=data.get("siteId"), Alarm_type=int(data.get("alarm_type")), is_active=True
            ).select_related("aisle_group").order_by("-created_time")
            serializer = AlarmListSerializer(alarms, many=True)
            return Response({"status": 200, "data": serializer.data})
        except Exception as err:
            return Response({"status": 500, "msg": str(err)})


class ConsumptionAlarmsAPI(APIView):
    """API view for /api/consumptionAlarms/ (POST; Login required (default)). Reads AlarmNotifications.
    Takes end_date, site_id, start_date. Returns data, msg, status.

    Origin: Ashu
    """
    def post(self, request):
        """POST /api/consumptionAlarms/. Request fields: end_date, site_id, start_date. Response keys:
        data, msg, status.

        Origin: Ashu
        """
        data = request.data
        try:
            site_id = int(data.get("site_id", 0))
            if not site_id:
                return Response({"status": 400, "msg": "site_id is required"})

            alarms_qs = AlarmNotifications.objects.filter(
                site_id=site_id, Alarm_type__in=[7, 8], is_active=True
            )

            start_date_str = data.get("start_date")
            end_date_str = data.get("end_date")

            if start_date_str and end_date_str:
                start_date = datetime.strptime(start_date_str, "%Y/%m/%d")
                end_date = datetime.strptime(end_date_str, "%Y/%m/%d")
                end_date = end_date.replace(hour=23, minute=59, second=59)
                alarms_qs = alarms_qs.filter(
                    created_time__gte=start_date, created_time__lte=end_date
                )

            alarms_qs = alarms_qs.order_by("-created_time")

            response_data = []
            for alarm in alarms_qs:
                aisle_name = (
                    alarm.aisle_group.aisleGroupName
                    if hasattr(alarm, "aisle_group") and alarm.aisle_group
                    else str(alarm.object_id) if alarm.object_id else ""
                )
                response_data.append(
                    {
                        "id": alarm.id,
                        "alarm_type": alarm.get_Alarm_type_display(),
                        "priority": alarm.get_Alarm_priority_display(),
                        "aisle_group": aisle_name,
                        "created_time": alarm.created_time.strftime(
                            "%Y-%m-%d %H:%M:%S"
                        ),
                    }
                )
            return Response({"status": 200, "data": response_data})
        except Exception as e:
            return Response({"status": 500, "msg": str(e)})
