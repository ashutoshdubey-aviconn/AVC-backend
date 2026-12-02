from django.contrib import admin

from wareApp.mqtt.services.cooldown import release_recovery_request
from .models import (
    PendingEmail,
    AisleGroup,
    AisleLight,
    AisleInfo,
    AisleSyncRecoveryStatus,
    AlarmNotifications,
    AlarmSetting,
    BlockInfo,
    CustomerInfo,
    CustomerSiteManager,
    DGAlertsData,
    DGFuelAlertsData,
    DailyLoadData,
    DailySiteReading,
    DgFuelConsumptionData,
    DgUnitConsumption,
    Email_History,
    FansData,
    FireEquipmentsSystem,
    FireEquipmentsSystemType,
    FirePumpAlarm,
    Floor,
    HomeGatewayId,
    HourlyLoadData,
    HourlySiteReading,
    Image,
    LightsData,
    MainsDgLoadData,
    MeterDisconnectionEvent,
    MeterSource,
    MonthlyLoadSharePercentage,
    MonthlyMinMaxLoadData,
    MqttDeadLetter,
    Panel,
    PowerFactorData,
    RawLoadData,
    RecoveryMonitor,
    SensorAisleUnitConsumption,
    Site,
    SiteBaseline,
    SiteCeleryPing,
    SiteConsumptionPing,
    SiteLoadParameters,
    SiteLoadPower,
    SupplyLoadTimeShare,
    User,
)


@admin.register(HourlySiteReading)
class HourlyReadingFields(admin.ModelAdmin):
    """Django admin page for HourlySiteReading.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["associated_Site", "aisle_group"]

    list_display = [
        "associated_Site",
        "aisle_group",
        "unit_consumption",
        "reading_from",
        "reading_to",
    ]


@admin.register(SupplyLoadTimeShare)
class SupplyTimeShareFields(admin.ModelAdmin):
    """Django admin page for SupplyLoadTimeShare.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["site"]

    list_display = [
        "site",
        "power_source",
        "hourly_run_time",
        "reading_from",
        "reading_to",
    ]


@admin.register(SiteLoadPower)
class SiteLoadPowerAdmin(admin.ModelAdmin):
    """Django admin page for SiteLoadPower.

    Origin: Ashu
    """
    list_display = ["Associated_Site", "Supply_Source", "Status"]
    readonly_fields = ("Supply_Source", "Meter_Number")


@admin.register(MonthlyLoadSharePercentage)
class MonthlyLoadSharePercentageAdmin(admin.ModelAdmin):
    """Django admin page for MonthlyLoadSharePercentage.

    Origin: Ashu
    """
    list_select_related = ["site"]
    list_display = [
        "site",
        "power_source",
        "for_month",
        "monthly_time_based_percentage",
        "monthly_energy_based_percentage",
    ]


@admin.register(DailySiteReading)
class DailyReadingFields(admin.ModelAdmin):
    """Django admin page for DailySiteReading.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["associated_Site", "aisle_group"]
    list_display = [
        "associated_Site",
        "aisle_group",
        "leg_id",
        "unit_consumption",
        "reading_for",
    ]


@admin.register(SiteBaseline)
class SiteBaselineFields(admin.ModelAdmin):
    """Django admin page for SiteBaseline.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["associated_site_id", "aisle_group"]
    list_display = [
        "associated_site_id",
        "aisle_group",
        "leg_id",
        "baseline_value",
        "baseline_from",
        "baseline_to",
    ]


class AisleLightInline(admin.TabularInline):
    """Light groups of an aisle (count x watt), edited on the aisle's admin page (2026-12-02).

    Origin: Ashu
    """
    model = AisleLight
    fields = ["label", "watt", "count"]
    extra = 0


@admin.register(AisleGroup)
class AisleGroupFields(admin.ModelAdmin):
    """Django admin page for AisleGroup.

    Origin: Ashu (changed from main)
    """
    inlines = [AisleLightInline]
    list_select_related = ["site"]
    list_display = [
        "site",
        "aisleGroupName",
        "attached_leg_id",
        "power_source",
        "dg_fuel_enabled",
        "dg_fuel_provider",
        "dg_fuel_vehicle_number",
    ]
    list_filter = ["power_source", "dg_fuel_enabled", "dg_fuel_provider"]
    search_fields = ["site__site_name", "aisleGroupName", "attached_leg_id"]


@admin.register(Site)
class SiteFields(admin.ModelAdmin):
    """Django admin page for Site.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["customer"]
    search_fields = ["site_name"]
    list_display = [
        "id",
        "customer",
        "site_name",
        "site_type",
        "location",
        "nl_operation_hours",
        "high_consumption_units",
        "bypass_consumption_units",
        "light_buffer_percent",
    ]


@admin.register(Floor)
class FloorFields(admin.ModelAdmin):
    """Django admin page for Floor.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["site"]
    list_display = ["id", "site", "floor"]


@admin.register(Email_History)
class EmailHistoryAdmin(admin.ModelAdmin):
    """Django admin page for Email_History.

    Origin: Ashu (changed from main)
    """
    list_display = ["deviceName", "fire_site", "email_for"]


@admin.register(HourlyLoadData)
class HourlyLoadDataAdmin(admin.ModelAdmin):
    """Django admin page for HourlyLoadData.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["site", "aisle_group"]
    list_display = [
        "id",
        "site",
        "aisle_group",
        "load_data",
        "created",
        "epoch_time",
        "updated_on",
    ]


@admin.register(DailyLoadData)
class DailyLoadDataAdmin(admin.ModelAdmin):
    """Django admin page for DailyLoadData.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["site", "aisle_group"]
    list_display = [
        "id",
        "site",
        "aisle_group",
        "load_data",
        "created",
        "epoch_time",
        "updated_on",
    ]


@admin.register(MainsDgLoadData)
class MainsDgLoadDataAdmin(admin.ModelAdmin):
    """Django admin page for MainsDgLoadData.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["site", "aisle_group"]
    list_display = [
        "id",
        "site",
        "aisle_group",
        "load_data",
        "created",
        "epoch_time",
        "updated_on",
    ]


class DgFuelConsumptionDataAdmin(admin.ModelAdmin):
    """Django admin page for dg fuel consumption data.

    Origin: Ashu (changed from main)
    """
    list_display = ["vehicle_number", "fuel_consumption", "epoch_time"]


@admin.register(DgUnitConsumption)
class DgUnitConsumptionAdmin(admin.ModelAdmin):
    """Django admin page for DgUnitConsumption.

    Origin: Ashu (changed from main)
    """
    list_select_related = ["aisle_group"]
    list_display = [
        "id",
        "aisle_group",
        "unit_consumption",
        "dg_fuel_consumption",
        "fuel_provider",
        "fuel_vehicle_number",
        "dg_start_date",
        "dg_end_date",
        "created",
        "epoch_time",
    ]


@admin.register(SensorAisleUnitConsumption)
class SensorAisleUnitConsumptionAdmin(admin.ModelAdmin):
    """Django admin page for SensorAisleUnitConsumption.

    Origin: Ashu (changed from main)
    """
    list_display = ["leg_id", "unit_consumption", "reading_for"]


@admin.register(DGFuelAlertsData)
class DGFuelAlertDataAdmin(admin.ModelAdmin):
    """Django admin page for DGFuelAlertsData.

    Origin: Ashu (changed from main)
    """
    list_display = [f.name for f in DGFuelAlertsData._meta.get_fields()]


admin.site.register(User)
admin.site.register(CustomerInfo)
admin.site.register(Image)
admin.site.register(BlockInfo)
admin.site.register(AisleInfo)
admin.site.register(Panel)
admin.site.register(MeterSource)
admin.site.register(HomeGatewayId)
admin.site.register(FirePumpAlarm)
admin.site.register(FireEquipmentsSystem)
admin.site.register(FireEquipmentsSystemType)
admin.site.register(FansData)
admin.site.register(LightsData)
admin.site.register(RawLoadData)
admin.site.register(PowerFactorData)
admin.site.register(MonthlyMinMaxLoadData)
admin.site.register(DGAlertsData)
admin.site.register(DgFuelConsumptionData)
admin.site.register(CustomerSiteManager)
admin.site.register(SiteLoadParameters)
admin.site.register(MeterDisconnectionEvent)


@admin.register(SiteConsumptionPing)
class SiteConsumptionPingAdmin(admin.ModelAdmin):
    """Django admin page for SiteConsumptionPing.

    Origin: Ashu
    """
    list_select_related = ["site"]
    list_display = [
        "site",
        "home_gateway_id",
        "is_late_ping",
        "consumption_ping_time",
        "updated_on",
    ]




@admin.register(SiteCeleryPing)
class SiteCeleryPingAdmin(admin.ModelAdmin):
    """Django admin page for SiteCeleryPing.

    Origin: Ashu
    """
    list_select_related = ["site"]
    list_display = [
        "site",
        "home_gateway_id",
        "leg_id",
        "aisle_group",
        "unit_consumption",
        "celery_ping_time",
        "updated_on",
    ]




def _retry_recovery(monitors):
    """Re-arm failed/timed-out requests: the next gap packet publishes again.

    Origin: Ashu
    """
    count = 0
    for monitor in monitors:
        monitor.status = "timeout"
        monitor.attempt = 0
        monitor.is_active = True
        monitor.failed_reason = None
        monitor.save(update_fields=["status", "attempt", "is_active", "failed_reason"])
        # Note: with the per-process LocMem cache this clears the cooldown of
        # the web process only; the worker's copy expires after the cooldown
        # (MQTT_RECOVERY_REQUEST_COOLDOWN_SECONDS). A shared Redis cache
        # (REDIS_URL) makes it immediate.
        if monitor.leg_id:
            release_recovery_request(monitor.site_id, "aisle", monitor.leg_id)
        else:
            release_recovery_request(monitor.site_id, "source", monitor.power_source)
        AisleSyncRecoveryStatus.objects.filter(recovery_monitor=monitor).update(
            sync_status="missing", last_error=None
        )
        count += 1
    return count


@admin.register(AisleSyncRecoveryStatus)
class AisleSyncRecoveryStatusAdmin(admin.ModelAdmin):
    """Django admin page for AisleSyncRecoveryStatus.

    Origin: Ashu
    """
    list_display = [
        "site",
        "home_gateway_id",
        "aisle_group",
        "power_source",
        "leg_id",
        "sync_status",
        "is_sync_gone",
        "has_data_loss",
        "missing_slots",
        "recovered_slots",
        "last_sync_at",
        "updated_at",
    ]
    list_filter = ["sync_status", "is_sync_gone", "has_data_loss", "site"]
    search_fields = ["site__site_name", "home_gateway_id", "leg_id"]
    actions = ["retry_failed_recovery"]

    @admin.action(description="Retry recovery for selected (failed) rows")
    def retry_failed_recovery(self, request, queryset):
        """Admin action: re-arms the failed or timed-out recovery requests behind the selected aisle
        sync rows, so the gateway is asked again.

        Origin: Ashu
        """
        monitors = RecoveryMonitor.objects.filter(
            id__in=queryset.exclude(recovery_monitor__isnull=True).values(
                "recovery_monitor_id"
            ),
            status__in=("failed", "timeout"),
        )
        self.message_user(request, f"{_retry_recovery(monitors)} request(s) re-armed.")


@admin.register(RecoveryMonitor)
class RecoveryMonitorAdmin(admin.ModelAdmin):
    """Django admin page for RecoveryMonitor.

    Origin: Ashu
    """
    list_display = [
        "id",
        "site",
        "recovery_type",
        "status",
        "attempt",
        "leg_id",
        "power_source",
        "missing_from",
        "missing_to",
        "expected_slots",
        "recovered_slots",
        "error_slots",
        "spike_at",
        "requested_at",
        "is_active",
    ]
    list_filter = ["recovery_type", "status", "is_active", "site"]
    search_fields = ["site__site_name", "gateway_id", "leg_id", "failed_reason"]
    readonly_fields = [
        "requested_at",
        "response_received_at",
        "applied_at",
        "verified_at",
        "spike_at",
    ]
    actions = ["retry_recovery"]

    @admin.action(description="Retry selected failed / timed-out requests")
    def retry_recovery(self, request, queryset):
        """Admin action: re-arms the selected failed or timed-out recovery requests and reports how
        many were re-armed.

        Origin: Ashu
        """
        count = _retry_recovery(queryset.filter(status__in=("failed", "timeout")))
        self.message_user(request, f"{count} request(s) re-armed.")


@admin.register(MqttDeadLetter)
class MqttDeadLetterAdmin(admin.ModelAdmin):
    """Django admin page for MqttDeadLetter.

    Origin: Ashu
    """
    list_display = ["id", "message_type", "site_id", "gateway_id", "created_at", "is_resolved"]
    list_filter = ["message_type", "is_resolved"]
    search_fields = ["gateway_id", "error", "payload"]
    readonly_fields = ["message_type", "site_id", "gateway_id", "payload", "error", "created_at"]


@admin.register(AlarmSetting)
class AlarmSettingAdmin(admin.ModelAdmin):
    """Per site and alarm type: Auto / Manual (threshold) / Off and e-mail groups.

    Origin: Ashu
    """

    list_display = (
        "site", "alarm_type", "mode", "threshold", "email_software", "email_ground",
        "repeat_tolerance_percent",
    )
    list_editable = ("mode", "threshold", "email_software", "email_ground")
    list_filter = ("alarm_type", "mode", "email_software", "email_ground")
    search_fields = ("site__site_name",)
    autocomplete_fields = ("site",)


@admin.register(AlarmNotifications)
class AlarmNotificationsAdmin(admin.ModelAdmin):
    """The single alarm table (consumption, meter, gateway, power and DG).

    Origin: Ashu
    """

    list_display = [
        "id", "site_id", "Alarm_type", "Alarm_priority", "aisle_group", "power_source",
        "created_time", "last_seen", "occurrences", "is_active",
    ]
    list_filter = ["Alarm_type", "Alarm_priority", "is_active"]
    search_fields = ["site_id__site_name", "to_do", "power_source"]
    list_select_related = ["site_id", "aisle_group"]
    date_hierarchy = "created_time"


@admin.register(PendingEmail)
class PendingEmailAdmin(admin.ModelAdmin):
    """Alarm e-mails waiting for a retry (docs/mqtt-flows/EMAIL_RETRIES.md).

    Origin: Ashu
    """

    list_display = ("id", "summary", "attempts", "first_failed_at", "next_try_at", "last_error")
    ordering = ("first_failed_at",)
