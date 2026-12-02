# Lights per aisle and max possible units

Added 2026-12-02 (user idea). On the test server only; main not deployed.

## Idea

Store each aisle's lights (any mix of sizes: 20 W tubes, 40 W, 200 W highbay ...),
work out the units they use in a day from the operation hours, and a **max** with a
buffer for other loads on the same meter. A day above the max raises an alarm.

Decided with the user (2026-12-02):

| Question | Decision |
|---|---|
| Where are lights entered | Per aisle (readings are stored per aisle) |
| Buffer for other loads | Percent of the lights' units, default 20 %, per site |
| A day above the max | Kept as reported; alarm 18 Above Max Possible Consumption |
| Hours | EL aisles 24 h; NL aisles the site's NL operation hours |

## Calculation (`wareApp/light_capacity.py`)

| Value | Formula |
|---|---|
| Connected load (kW) | sum(count x watt) / 1000 |
| Hours | EL 24 h; NL `Site.nl_operation_hours`, else the baseline's working hours |
| Expected units / day | connected kW x hours |
| Max units / day | expected x (1 + `Site.light_buffer_percent` / 100) |
| Max units / hour | connected kW x (1 + buffer %) |

Example: 40 x 20 W + 10 x 200 W = 2.8 kW; NL 12 h -> 33.6 kWh/day; +20 % -> **40.32 kWh/day**
(3.36 kWh/h). A big aisle of 5,000 x 200 W highbay at 12 h -> 12,000 kWh/day expected.

An aisle without light groups has no max: nothing changes for it.

## Data

- `AisleLight` (table `wareApp_aislelight`, migration 0122): aisle, label, watt (1-5,000),
  count (1-100,000). Migration 0122 copied the old `AisleGroup.total_lights` +
  `one_light_watt` into one group per aisle (11 aisles on test, sites 1 and 2); the old
  fields are unchanged.
- `Site.light_buffer_percent` (default 20).
- The old `LightsData` table (fixed 18 / 20 / 24 / 36 / 40 W columns, not linked to a site)
  is not used.

## Alarm 18: Above Max Possible Consumption

`consumption_alarms.check_above_max_possible`, run with the other daily alarms (day end
and after recovery rewrites a day). The day's stored consumption above the aisle's max
-> one alarm per aisle per day, High priority, e-mailed, closed at the end of its day.
Needs no baseline. Auto / Off in alarm settings. See `docs/alarms/ALARM_CATALOGUE.xlsx`.

## API (Super Admin)

- `GET /api/aisleLights/?site_id=` -> every aisle shown under the site (merged sites
  included): groups, supply, hours, lights, connected_kw, expected_daily_kwh,
  max_daily_kwh, max_hourly_kwh; site totals; buffer_percent.
- `POST /api/aisleLights/ {site_id, aisle_id, groups: [{label, watt, count}]}` replaces
  an aisle's groups (`[]` removes them).
- `POST /api/aisleLights/ {site_id, buffer_percent}` sets the buffer (0-500).

## Frontend

Site page -> **Lights & Max Units** (Super Admin): table of aisles, edit an aisle's
groups in place (common watt sizes offered, any watt allowed), buffer %, site totals.
Also in Django admin on the aisle page.

## Tests

`wareApp/tests/test_aisle_lights.py` (15), `aisle-lights.component.spec.ts` (5).

## Not done

- No lights entered on any real aisle yet (to be filled by the team).
- The 10,000 kWh daily cap on saving sites is unchanged (a real aisle above 10,000 kWh
  a day would still be stored as 0); see the open question on a separate daily limit.
