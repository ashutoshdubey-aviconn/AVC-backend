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

Rule decided with the user on 2026-12-03 (replaces "normal x 150 %" of 2 Dec, see "Paused" below).
After going live an aisle uses less than its baseline (that is the saving). Its **normal** use is
the average of 7 complete days with data; the High limit lets it use half of the saving back.

User's example: baseline 100 kWh/day, normal 30 -> saving 70 -> 50 % of 70 = 35 -> **High at 65**.

| Value | Rule | Setting |
|---|---|---|
| Normal use (`AisleGroup.normal_daily_kwh`, days `limits_from`..`limits_to`) | baseline date in the last 30 days: average of its first N days (e.g. 1-7 Nov), once all are complete; older baseline: average of the last N days with a stored daily total (within 30 days), worked out again every 7 days | `Site.limits_sample_days` (5-7, default 7) |
| High Consumption limit (`AisleGroup.high_consumption_units`) | normal + gap % x (baseline - normal); a normal at or above the baseline gives the baseline | `Site.high_consumption_gap_percent` (0-100, default 50) |
| Aisle without a normal yet | the old rule: baseline x `high_consumption_baseline_percent` (75 %) | - |
| Bypassed | unchanged: a day at or above the aisle's baseline | - |
| Light buffer (`Site.light_buffer_percent`) | the smallest % that keeps every aisle with lights under its max on those days, + 10, at least 20 | typed buffer kept (`Site.light_buffer_manual`) |

- **Days with 0 kWh never count** (user decision 3 Dec: a gateway or server off day pulls the
  average down). New baseline: the first days *with use* after the baseline date (a 0 day is
  replaced by the next day). Older baseline: the last days with use in 30 days; 5 or 6 are enough
  when there are not 7. Fewer: no normal, the worked-out limit is cleared and the old 75 % rule
  applies. On test (3 Dec): 414 aisles recalculated, 41 limits went up (their window had a 0 day),
  5 aisles cleared (sites 29, 54, 127, 134: almost no use).
- High Consumption uses the aisle's own limit first, then the site's `high_consumption_units`,
  then baseline x 75 %.
- A typed limit (`AisleGroup.limits_manual`) is never overwritten; "Back to automatic" clears it.
- The baseline used is stored (`AisleGroup.limits_baseline`). A new baseline (other value or
  date) clears the worked-out limit (old 75 % rule meanwhile) until its own first days are complete.
- Job: Celery beat `store_alarm_limits` every 6 h (`ALARM_LIMITS_CHECK_SECONDS`, 0 = off).
- Migration 0125: `Site.high_consumption_avg_percent` removed, `Site.high_consumption_gap_percent`,
  `AisleGroup.limits_to`, `AisleGroup.limits_baseline` added.

### Result on test (3 Dec, first run of the new rule)

419 aisles got a limit (all from the recent days; test was off part of Nov, so some windows span
20 Nov - 2 Dec). No limit is below 50 % of its baseline (the lowest possible, for aisles that use
nothing); median limit = 57 % of the baseline. Day-end High Consumption alarms these limits give
(rough replay): 1 Dec 1 (old 75 % rule 0), 2 Dec 9 (old rule 10); the 2 Dec run of the 150 % rule
gave 38.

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

Decided 3 Dec: the gap rule above (recent 7 days for older baselines, gap 50 % per site, old
75 % rule only without a normal); the job was turned back on (line removed from `.env`).

## API (Super Admin)

- `GET /api/alarmLimits/?site_id=` -> settings (`limits_sample_days`, `high_consumption_gap_percent`,
  light buffer) and per aisle: baseline and its date, `normal_from` / `normal_to` / `normal_days`
  ("first" or "recent"), normal, High limit, Bypassed at, typed or not, state ("worked out",
  "typed", "waiting until ...", "waiting for 7 days with data", "no baseline").
- `POST /api/alarmLimits/` with `site_id` and one of `settings {limits_sample_days,
  high_consumption_gap_percent}`, `aisle_id + high_consumption_units` (typed), `aisle_id + auto`,
  `light_buffer_auto`, `recalculate`.
- `POST /api/baselineSetup/` takes `site_visible` and `live_date` (and `legs` for the ticked aisles);
  the preview returns `site_settings {current, new}`.

## Frontend (Automatic baseline)

Include tick per aisle (header tick for all; left-out aisles greyed, their errors don't block),
"Visible to customer users", "Live date", and the **Alarm limits after going live** panel (open by
default, Show / Hide next to Calculate) next to the Lights & Max Units panel.

## Tests

`wareApp/tests/test_aisle_limits.py` (16), `alarm-limits.component.spec.ts` (3), 2 specs in
`baseline-setup.component.spec.ts`.
