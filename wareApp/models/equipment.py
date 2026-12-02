"""Fire equipment inventory, lights and fans."""

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from .setup import AisleGroup, Site


class FireEquipmentsSystemType(models.Model):
    """Table wareApp_fireequipmentssystemtype: fire equipments system type. Fields: site, devicename,
    categories.

    Origin: main (unchanged)
    """
    site = models.ForeignKey(Site, on_delete=models.CASCADE, null=True, blank=True)
    devicename = models.CharField(max_length=30, null=True, blank=True)
    categories = models.CharField(max_length=30, null=True, blank=True)

    def __str__(self):
        """Text for this row in admin and logs: self.devicename.

        Origin: main (unchanged)
        """
        return self.devicename


class FireEquipmentsSystem(models.Model):
    """Table wareApp_fireequipmentssystem: fire equipments system. Fields: deviceType, assetNo,
    modelNo, loaction, Warrenty_till, last_service, next_service, updatedBy.

    Origin: main (unchanged)
    """
    deviceType = models.ForeignKey(
        FireEquipmentsSystemType, on_delete=models.CASCADE, null=True, blank=True
    )
    assetNo = models.CharField(max_length=20, null=True, blank=True)
    modelNo = models.CharField(max_length=30, null=True, blank=True)
    loaction = models.CharField(max_length=30, null=True, blank=True)
    Warrenty_till = models.DateField(blank=True, null=True)
    last_service = models.DateField(blank=True, null=True)
    next_service = models.DateField(blank=True, null=True)
    updatedBy = models.CharField(max_length=25, blank=True, null=True)

    def __str__(self):
        """Text for this row in admin and logs: self.modelNo.

        Origin: main (unchanged)
        """
        return self.modelNo


class LightsData(models.Model):
    """Table wareApp_lightsdata: lights data. Fields: areaName, totalLights, watt_18_Lights,
    watt_20_Lights, watt_24_Lights, watt_36_Lights, watt_40_Lights, totalWattLights, totalUnits.

    Origin: main (unchanged)
    """
    areaName = models.CharField(max_length=40, null=True, blank=True)
    totalLights = models.IntegerField(null=True, blank=True)
    watt_18_Lights = models.IntegerField(null=True, blank=True)
    watt_20_Lights = models.IntegerField(null=True, blank=True)
    watt_24_Lights = models.IntegerField(null=True, blank=True)
    watt_36_Lights = models.IntegerField(null=True, blank=True)
    watt_40_Lights = models.IntegerField(null=True, blank=True)
    totalWattLights = models.IntegerField(null=True, blank=True)
    totalUnits = models.FloatField(null=True, blank=True)

    def __str__(self):
        """Text for this row in admin and logs: self.areaName.

        Origin: main (unchanged)
        """
        return self.areaName


class AisleLight(models.Model):
    """Table wareApp_aislelight: one group of identical lights on an aisle (e.g. 40 lights of 20 W,
    10 highbay lights of 200 W). An aisle can have any number of groups; the max possible units of
    the aisle are worked out from them (wareApp/light_capacity.py, decided 2026-12-02).

    Origin: Ashu
    """
    aisle = models.ForeignKey(AisleGroup, on_delete=models.CASCADE, related_name="light_groups")
    label = models.CharField(max_length=50, blank=True, default="")
    watt = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5000)])
    count = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(100000)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["aisle_id", "id"]

    def __str__(self):
        """Text for this row in admin and logs, e.g. "40 x 20 W (Tube)".

        Origin: Ashu
        """
        return f"{self.count} x {self.watt} W" + (f" ({self.label})" if self.label else "")


class FansData(models.Model):
    """Table wareApp_fansdata: fans data. Fields: areaName, totalFans, watt_80_Lights, watt_100_Lights,
    totalWattFans, totalUnits.

    Origin: main (unchanged)
    """
    areaName = models.CharField(max_length=40, null=True, blank=True)
    totalFans = models.IntegerField(null=True, blank=True)
    watt_80_Lights = models.IntegerField(null=True, blank=True)
    watt_100_Lights = models.IntegerField(null=True, blank=True)
    totalWattFans = models.IntegerField(null=True, blank=True)
    totalUnits = models.FloatField(null=True, blank=True)

    def __str__(self):
        """Text for this row in admin and logs: self.areaName.

        Origin: main (unchanged)
        """
        return self.areaName
