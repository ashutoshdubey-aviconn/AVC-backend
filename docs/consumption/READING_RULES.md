# Consumption reading rules

How hourly and daily consumption readings are cleaned and added up before they
are stored. Both rules live in one place, `wareApp/models/cleaning.py`, and every write
path uses them.

| Rule | Function (`wareApp/models/cleaning.py`) | Since |
|---|---|---|
| 1. 10,000 kWh glitch limit | `reading_capped`, `cap_reading`, `cap_reading_row` | 2026-11-03 |
| 1b. Garbage limit (1,000,000 kWh), every site type | `reading_limit`, `GARBAGE_READING_KWH` | 2026-12-02 |
| 2. Spikes left out of the day total | `hour_counts_in_day` | 2026-11-05 |

## Site types

| `Site.site_type` | Name | What is metered | Rule 1 | Rule 2 |
|---|---|---|---|---|
| 1 | WH-metering | The whole warehouse (mains, DG, solar) | No (only 1b) | No |
| 2 | WH energy saving | Aisles with our product installed | Yes | Yes |
| 5 | WH submetering | Aisles without our product | Yes | Yes |
| 3, 4 | Fire, FEMS | No consumption readings | No | No |

On WH-metering sites a big value is genuine (a whole warehouse can use more
than 10,000 kWh), so neither rule applies there, except the garbage limit (1b).

## Rule 1: 10,000 kWh glitch limit

**Rule.** On saving and submetering sites, an hourly or daily reading above
10,000 kWh (`MAX_READING_KWH`) is a meter glitch. It is stored as 0, and its
saving is set to the baseline (as the original code did).

**Why.** Meters and gateways sometimes send nonsense, for example
4,456,134,061,171 kWh in one hour (site 138, 3 Nov), or the meter's running
total instead of the hour's use (about 55,000 kWh, site 151).

**Before 2026-11-03** the limit was applied inconsistently. The model `save()`
capped every site type, which could zero genuine WH-metering totals. Live
packets and daily recovery capped only saving sites, so submetering was not
protected. Hourly recovery and batch updates did not cap at all.

**Write paths**

| Path | Code |
|---|---|
| Model `save()` (hourly and daily) | `CleanReadingMixin.clean_reading_values` |
| Live packet values (hour totals from the gateway) | `mqtt/consumption.py` `_cap_warehouse_saving_values` |
| Per-packet daily total update | `mqtt/consumption.py` `_daily_updates` |
| Batch path, every row before the bulk write | `mqtt/consumption_batch.py` (`cap_reading_row`) |
| Hourly recovery packets | `mqtt/hourly_consumption_recovery.py` |
| Daily recovery packets | `mqtt/daily_consumption_recovery.py` |
| `resync_daily_totals` command (glitch detection) | `management/commands/resync_daily_totals.py` |

**Example.** Hours 6,000 / 6,500 / 20,000 kWh on one day:

| | WH-metering | Saving / submetering |
|---|---|---|
| 20,000 hour | 20,000 (kept) | 0 |
| Day total | 32,500 | 12,500 is above 10,000, so 0 (saving = baseline) |

## Rule 1b: garbage limit on every site type (2026-12-02)

**Rule** (user decision 2026-12-02): "e values" are never stored, on any site type;
above 10,000 kWh is stored only on WH-metering. A reading above
`GARBAGE_READING_KWH` = 1,000,000 kWh is stored as 0 (saving = baseline) on
every site type. `reading_limit(site)` gives each site's limit: 10,000 on saving /
submetering, 1,000,000 on the others; all write paths above use it.

**Why.** Site 116 (WH-metering) stored 2.03e28 kWh on 27 Nov 11:00 on main, because
WH-metering had no upper limit. On main: 8 WH-metering hours at or above 1e9 kWh
(sites 116 and 145, 23 Oct - 27 Nov, largest 3.0e35). Real WH-metering hours since
1 Sep: 99th percentile under 250 kWh, largest 24,190 kWh (site 145).

| Value in one hour | WH-metering | Saving / submetering |
|---|---|---|
| 9,000 kWh | kept | kept |
| 30,000 kWh | kept | 0 |
| 2.03e28 kWh | 0 | 0 |

Test: `GarbageReadingTests` in `wareApp/tests/test_reading_cap.py`. Existing rows were
not changed.

**Stored data.** Existing rows above 10,000 kWh (about 1,155 hourly and 83
daily, on test and main) were not changed, on hold until the manager decides.

## Rule 2: spikes are left out of the day total

**Rule.** On saving and submetering sites, when an aisle's hours are added up
into its day total, an hour that is **bigger than the aisle's whole daily
baseline** is left out. All other hours count as normal.
- The hour row itself is kept as stored. It shows on the hourly chart, and the
  Consumption Spike alarm (type 17) still reports it.
- The day's saving = daily baseline - the counted total.
- Without a baseline (0 or none), every hour counts.

**Why.** Since the consumption fix on this branch, a day total is the sum of
its hourly rows. One bad hour below 10,000 kWh therefore inflated the whole
day. In the 30 days before 2026-11-05, main had 39 such aisle-days, all on
saving sites. The test is the same one the Consumption Spike alarm uses for a
"meter jump" (`find_spikes`), so the totals and the alarm agree on which hours
are spikes.

**Example.** Site 138, F1-C-Section-EL, daily baseline 57.7 kWh, 30 Oct:

| | kWh |
|---|---|
| All 24 hours | 6,456.66 |
| - 04:00 meter jump | - 3,290.3 |
| - 12:00 meter jump | - 3,162.2 |
| **Day total (22 normal hours)** | **4.17** |
| Day saving (57.7 - 4.17) | 53.53 |

**Spike hours** (the first hour after a gateway gap) carry the real energy of
the missed hours, so they are counted. Only if a gap is so long that the
spike hour is bigger than the whole daily baseline (about a day or more of
missed data) is it treated as a spike and left out.

**Paths that add up a day from its hours**

| Path | Code |
|---|---|
| Per-packet daily update and first packet of the day | `mqtt/consumption.py` `_counted_hours` |
| Batch path | `mqtt/consumption_batch.py` `_day_total` |
| HTTP recovery upload | `recovery/processor.py` `update_daily_from_hourly` |
| `resync_daily_totals` command | `management/commands/resync_daily_totals.py` |

The gateway's daily recovery packet sends a ready-made day total, not hours, so
rule 2 cannot apply there (rule 1 does).

**Alarms (since 2026-11-16).** High Consumption and Bypassed are **verified
from the hourly rows, not from the stored daily total**
(`mqtt/services/consumption_alarms.py` `verified_day_total`): the day's hours
are added up and every spike hour is left out - a meter jump, or a spike hour
after a gap, which is found by looking back into the two previous days' hours
(a gap that started yesterday). A stored daily total can still hold a spike hour
(e.g. a daily row copied from main's old code), so it only triggers the check
during the day. A day without any hourly row (stored by a daily recovery
packet) cannot be verified and uses the stored total. The alarm e-mail shows
"Counted from hourly data (kWh)" and the spikes not counted.

Case that led to it: site 114 (Myntra BGLR Inventory), F1-Outward&Hub area,
16 Nov. The gateway stored nothing from 14 Nov 20:00 to 16 Nov 08:00; the
09:00 hour carried the gap (43.60 kWh). A daily total copied from main (54.56,
old code) raised a false Bypassed on test; from the hours the day is 11.40 kWh,
below the 36.72 kWh baseline. To move such energy to the days it belongs to,
use the consumption spike spread (see [CONSUMPTION_SPIKE_SPREAD.md](CONSUMPTION_SPIKE_SPREAD.md)).

**Dashboard note.** On a day with a spike hour, the day total does not equal a
manual sum of the 24 hourly bars. The difference is exactly the spike hour(s),
which the Consumption Spike alarm lists.

**Past data.** Applies from now on. Past days are not recomputed. To apply the
rule to past days later:
`python manage.py resync_daily_totals --from YYYY-MM-DD --to YYYY-MM-DD [--site ID] --apply`
(dry run without `--apply`).

## Tests

- `wareApp/tests/test_reading_cap.py`: both rules for site types 1, 2 and 5;
  model save, live packet values, hourly / daily recovery, HTTP recovery day
  total.
- `wareApp/tests/test_consumption_batch.py`: the same packets through the
  per-packet and batch paths must store identical rows (glitch limit and spike
  hours per site type); `resync_daily_totals` on saving and WH-metering sites.
- `wareApp/tests/test_consumption_alarms.py` `SavingSiteSpikeTests`: Bypassed on
  a saving site counts the other hours and does not subtract the jump twice.

## Rolling back

Each rule is one commit (see [CHANGELOG](../CHANGELOG.md)); revert it and
redeploy. On the test server the previous files are kept in
`~/django_project/backups/deploy/` (named in the change log).
