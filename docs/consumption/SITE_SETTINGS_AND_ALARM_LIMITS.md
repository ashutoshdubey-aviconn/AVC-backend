# Site settings in the automatic baseline, and alarm limits after going live

Added 2026-12-02 (decided with the user while reviewing the Site fields). On the test server
only; main not deployed (main rollout is the colleague's).

## What was decided per Site field

| Field | Decision | Where |
|---|---|---|
| R/Y/B voltage max/min, R/Y/B PF threshold | Kept as they are. They **are** used: `wareApp/mqtt/load.py` reads them (names built as `{phase}_phase_...`) when the site has no alarm setting (voltage: only with `show_voltage_alarms`; PF: with `is_pf_visible`) or a Manual setting without a threshold. Entered in Django admin only. | unchanged |
| `total_no_of_aisles` | Counted automatically: aisles shown under the site (merged ones included), on every aisle save / move / delete; migration 0123 filled it. | `wareApp/aisle_limits.py` |
| `AisleGroup.is_active` | Set by the automatic baseline for the aisles in it; each aisle has an **Include** tick (all ticked), so rooms not baselined now stay as they are. | Automatic baseline |
| `Site.is_visible` (customer users see the site) | "Visible to customer users" tick in the automatic baseline, sent when changed. | Automatic baseline |
| `is_live` + `live_date` (saving counted from it) | Set live by the automatic baseline; **Live date** field (empty = the baseline start date; was "now"). | Automatic baseline |
| `nl_operation_hours` / start / end | Already asked in the automatic baseline (since 2026-11-26). | Automatic baseline |
| `high_consumption_units`, `bypass_consumption_units`, `high_consumption_baseline_percent`, `light_buffer_percent` | Worked out automatically from the first days after going live, with a manual option; all configurable (below). | daily job + Alarm limits panel |
| Every other field | Kept as it is. | - |

## Alarm limits after going live (`wareApp/aisle_limits.py`)

After going live an aisle uses less than its baseline (that is the saving), so its first days
after its baseline date are its normal use. Example: site 195 / 200, baseline date 1 Nov ->
1-7 Nov.

| Value | Rule | Setting |
|---|---|---|
| Normal use (`AisleGroup.normal_daily_kwh`) | average daily kWh of the aisle's first N days from its baseline date, once all N are complete | `Site.limits_sample_days` (5-7, default 7) |
| High Consumption limit (`AisleGroup.high_consumption_units`) | normal x % | `Site.high_consumption_avg_percent` (default 150) |
| Bypassed | unchanged: a day at or above the aisle's baseline | - |
| Light buffer (`Site.light_buffer_percent`) | the smallest % that keeps every aisle with lights under its max on those days, + 10, at least 20 | typed buffer kept (`Site.light_buffer_manual`) |

- High Consumption now uses the aisle's own limit first, then the site's
  `high_consumption_units`, then baseline x `high_consumption_baseline_percent` (75 %).
- A typed limit (`AisleGroup.limits_manual`) is never overwritten; "Back to automatic" clears it.
- A new baseline (another baseline date) makes the job work the limits out again.
- Job: Celery beat `store_alarm_limits` every 6 h (`ALARM_LIMITS_CHECK_SECONDS`, 0 = off).
- Buffers typed before 2 Dec (sites 195 and 200: 0 %) were marked typed on test.

First result on test (site 200, 1-7 Nov): HB-LDB1 normal 192.50 -> High 288.75 kWh/day
(baseline 204.92); HB-LDB2&3 normal 56.11 -> High 84.17 (baseline 69.62). These aisles save little
after going live (normal is 82-94 % of the baseline), so High at 150 % is above the baseline and
Bypassed fires first; a lower % (or a typed limit) is needed for High to matter on such sites.

## Paused on test (2026-12-03)

The first job run (2 Dec 23:41) gave 393 aisles a limit; 385 of them came from old baseline dates
(2019 to Sep 2026), so "normal" was years-old days, and small aisles got tiny limits (e.g. MEZ-OA
0.18 kWh/day, baseline 2.89). The 2 Dec day-end check raised 38 High Consumption alarms (38
e-mails); 32 would not have fired under the old rule (baseline x 75 %). On the user's request:

- the 385 automatic limits from baselines before Oct 2026 were cleared (those aisles use the old
  rule again); the 8 from the 1 Nov baselines of sites 195 / 198 were kept; typed limits: none;
  backup table `fov2_backup_aisle_limits_20261203` on test;
- the job is off on test (`ALARM_LIMITS_CHECK_SECONDS=0` in `warehouse/.env`, celerybeat
  restarted; `.env` backup `backups/deploy/env_before_limits_pause_20261202T185358`).

To be decided: which aisles get the post-live limit (only new baselines / recent days / off), a
floor (never below baseline x 75 %, or normal + N kWh), and whether "normal x 150 %" is High or a
lower priority.

## API (Super Admin)

- `GET /api/alarmLimits/?site_id=` -> settings and per aisle: baseline and its date, days averaged,
  normal, High limit, Bypassed at, typed or not, state ("worked out", "typed", "waiting until ...",
  "no baseline").
- `POST /api/alarmLimits/` with `site_id` and one of `settings {limits_sample_days,
  high_consumption_avg_percent}`, `aisle_id + high_consumption_units` (typed), `aisle_id + auto`,
  `light_buffer_auto`, `recalculate`.
- `POST /api/baselineSetup/` takes `site_visible` and `live_date` (and `legs` for the ticked aisles);
  the preview returns `site_settings {current, new}`.

## Frontend (Automatic baseline)

Include tick per aisle (header tick for all; left-out aisles greyed, their errors don't block),
"Visible to customer users", "Live date", and the **Alarm limits after going live** panel (open by
default, Show / Hide next to Calculate) next to the Lights & Max Units panel.

## Tests

`wareApp/tests/test_aisle_limits.py` (14), `alarm-limits.component.spec.ts` (3), 2 specs in
`baseline-setup.component.spec.ts`.
