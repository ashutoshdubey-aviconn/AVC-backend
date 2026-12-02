"""Max possible units of an aisle, worked out from its lights (decided 2026-12-02).

Each aisle can have any number of light groups (``AisleLight``: count x watt, e.g.
40 x 20 W tubes and 10 x 200 W highbay lights). From them:

* connected load (kW) = sum(count x watt) / 1000
* hours: EL aisles 24 h; NL aisles the site's ``nl_operation_hours``, else the
  aisle's baseline working hours (the same rule as the hourly baseline,
  wareApp/mqtt/services/baseline.py ``effective_hours``)
* expected units per day = connected kW x hours
* max units per day = expected x (1 + site.light_buffer_percent / 100); the buffer
  (default 20 %) allows for other loads on the same meter
* max units per hour = connected kW x (1 + buffer)

An aisle without light groups has no max (None): nothing changes for it.
A day above the max is stored as reported and raises the Above Max Possible
Consumption alarm (type 18, wareApp/mqtt/services/consumption_alarms.py).
"""

from dataclasses import dataclass
from datetime import date

from wareApp.mqtt.services.baseline import baseline_info, effective_hours, is_emergency_supply

DEFAULT_BUFFER_PERCENT = 20.0


@dataclass(frozen=True)
class AisleCapacity:
    """Lights of one aisle and the units they allow.

    Origin: Ashu
    """
    groups: tuple          # ((label, watt, count), ...)
    supply: str            # "EL" or "NL"
    hours: float | None    # None: NL aisle without NL hours or baseline hours
    buffer_percent: float

    @property
    def lights(self):
        """Number of lights on the aisle.

        Origin: Ashu
        """
        return sum(count for _, _, count in self.groups)

    @property
    def connected_kw(self):
        """Connected light load in kW.

        Origin: Ashu
        """
        return sum(watt * count for _, watt, count in self.groups) / 1000

    @property
    def expected_daily_kwh(self):
        """Units the lights use in a day of ``hours`` (None without hours or lights).

        Origin: Ashu
        """
        if not self.groups or not self.hours:
            return None
        return self.connected_kw * self.hours

    @property
    def max_daily_kwh(self):
        """Expected units plus the buffer: the most the aisle can use in a day.

        Origin: Ashu
        """
        expected = self.expected_daily_kwh
        return None if expected is None else expected * (1 + self.buffer_percent / 100)

    @property
    def max_hourly_kwh(self):
        """The most the aisle can use in one hour (all lights on, plus the buffer).

        Origin: Ashu
        """
        if not self.groups:
            return None
        return self.connected_kw * (1 + self.buffer_percent / 100)

    def as_dict(self):
        """JSON for the API (values rounded to 3 decimals).

        Origin: Ashu
        """
        r = lambda v: None if v is None else round(v, 3)  # noqa: E731
        return {
            "supply": self.supply,
            "hours": self.hours,
            "lights": self.lights,
            "connected_kw": r(self.connected_kw),
            "expected_daily_kwh": r(self.expected_daily_kwh),
            "max_daily_kwh": r(self.max_daily_kwh),
            "max_hourly_kwh": r(self.max_hourly_kwh),
        }


def buffer_percent(site):
    """The site's buffer %, or the default (20) when not set.

    Origin: Ashu
    """
    value = getattr(site, "light_buffer_percent", None)
    return DEFAULT_BUFFER_PERCENT if value is None else float(value)


def aisle_hours(site, aisle, day=None):
    """Hours the aisle's lights run in a day (see module docstring); None when unknown.

    Origin: Ashu
    """
    info = baseline_info(site.id, aisle.attached_leg_id, day or date.today())
    legacy = info[1] if info else None
    hours = effective_hours(site, aisle, legacy)
    return float(hours) if hours else None


def capacity(aisle, site=None, groups=None, day=None):
    """``AisleCapacity`` of ``aisle``. ``site``: the aisle's physical site (its hours and buffer);
    ``groups``: its light groups when already loaded.

    Origin: Ashu
    """
    site = site or aisle.site
    if groups is None:
        groups = [(g.label, g.watt, g.count) for g in aisle.light_groups.all()]
    return AisleCapacity(
        groups=tuple(groups),
        supply="EL" if is_emergency_supply(getattr(aisle, "aisleGroupName", "")) else "NL",
        hours=aisle_hours(site, aisle, day),
        buffer_percent=buffer_percent(site),
    )


MAX_WATT = 5000
MAX_COUNT = 100000
MAX_GROUPS = 50
MAX_BUFFER_PERCENT = 500


def whole_number(value, field, low, high):
    """Whole number from a request between low and high; ValueError naming the field otherwise.

    Origin: Ashu
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.")
    if number != int(number) or not low <= number <= high:
        raise ValueError(f"{field} must be a whole number from {low} to {high}.")
    return int(number)


def parse_groups(raw, where=""):
    """``[(label, watt, count)]`` from a request's groups list; ValueError with a clear message.
    ``where``: prefix for the messages (e.g. the aisle name).

    Origin: Ashu
    """
    prefix = f"{where}: " if where else ""
    if not isinstance(raw, list):
        raise ValueError(f"{prefix}groups must be a list of {{label, watt, count}}.")
    if len(raw) > MAX_GROUPS:
        raise ValueError(f"{prefix}at most {MAX_GROUPS} light groups per aisle.")
    groups = []
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{prefix}Group {i} must be {{label, watt, count}}.")
        label = str(item.get("label") or "").strip()
        if len(label) > 50:
            raise ValueError(f"{prefix}Group {i}: label is longer than 50 characters.")
        watt = whole_number(item.get("watt"), f"{prefix}Group {i}: watt", 1, MAX_WATT)
        count = whole_number(item.get("count"), f"{prefix}Group {i}: count", 1, MAX_COUNT)
        groups.append((label, watt, count))
    return groups


def save_groups(aisle, groups):
    """Replace ``aisle``'s light groups with ``groups`` ([(label, watt, count)]; [] removes them).

    Origin: Ashu
    """
    from wareApp.models import AisleLight

    AisleLight.objects.filter(aisle=aisle).delete()
    AisleLight.objects.bulk_create(
        [AisleLight(aisle=aisle, label=label, watt=watt, count=count) for label, watt, count in groups]
    )
