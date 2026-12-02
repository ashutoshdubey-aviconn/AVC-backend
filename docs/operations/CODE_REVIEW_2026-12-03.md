# Code review before the final update (2026-12-03)

User request: re-check the code from scratch for bugs, missing error / None handling and open
discussions, before the code is marked as the final update. The review itself changed nothing;
sections 1-3 were then fixed on the user's "Yes, fix first" (see "Fixed on 3 Dec" at the end).

## How it was checked

| Check | Result |
|---|---|
| `pyflakes` on `wareApp` and `warehouse` (no undefined names, no syntax problems) | 0 errors; 42 unused imports and about 45 unused variables (clean-up only) |
| Every API route (405) called with an empty body, unknown ids (999999) and text ids ("abc"), GET and POST, as Super Admin, in a test database | 14 routes crash (HTTP 500), list below; all others answer 200 / 4xx |
| Routes that answer without login (`AllowAny`), and two of them called on the test server without a token | 53 views open; customer personal data readable without login |
| Swallowed errors (`except: pass`), unguarded `[0]`, divisions | 9 silent `except ... pass`; divisions are guarded |
| Test server logs, last 24 h (Celery queues 1 / 2, `logges/debug.log`) | no code exceptions; repeated gateway diagnostics and 400s (below) |
| Django `check --deploy`; frontend production build | only HTTPS warnings (test is plain HTTP); frontend builds with no warnings |
| Full test suites | 648 Django OK, 88 frontend OK |
| Open items in `docs/features/FEATURE_TRACKER.xlsx`, `docs/operations/ISSUE_LIST.xlsx`, memory | listed in section 5 |

## 1. Security (high)

| # | Finding | Where | Seen on test |
|---|---|---|---|
| S1 | Customer personal data readable **without login**: `GET /api/customer/` returns every customer with username, e-mail, contact number and address; `/api/fetchAllCustomers/` returns usernames and e-mails. Code from main (unchanged), so main has the same. | `views/customer.py` `CustomerView`, `views/provisioning.py` `FetchAllCustomers` | 43 and 21 customers returned to a request without a token |
| S2 | Provisioning APIs create customers, sites, aisles and gateways **without login** (tracker F11, not started since 19 Nov). | `views/provisioning.py` (10 views) | code |
| S3 | 53 views in total are `AllowAny`: energy saving, load data, DG fuel, submetering and power charts and Excel downloads; anyone who knows a site id can read that site's data. Before closing them, check the frontend sends its token on each call. | `views/energy_saving.py` (11), `dg_fuel.py` (10), `provisioning.py` (10), `load.py` (6), `gateway.py` (5), `auth.py` (4, login / reset: must stay open), `submetering.py` (4), `power_distribution.py` (2), `customer.py` (1) | code |
| S4 | Open ping APIs: with a wrong user id the user filter fails silently and every site's pings are returned. | `views/gateway.py:77`, `:160` | code |
| S5 | CORS allows every origin (lower risk: the APIs use a token, not cookies). | `warehouse/settings.py` | test `CORS_ALLOW_ALL_ORIGINS=True` |

## 2. Crashes on bad input (medium): HTTP 500 instead of a clear 400

| Route | Bad input that crashes | Line |
|---|---|---|
| `alarmList/` | no `siteId`, or text | `views/alarms.py:29` |
| `baselineSetup/` | text `site_id` | `views/baseline.py:336` |
| `consumptionSpikeSpread/` | text `site_id` | `views/consumption_spike_spread.py:105` |
| `gateway-status/` (POST) | text id | `views/gateway.py` |
| `meter-disconnections/` | text `site_id` | `views/gateway.py:549` |
| `getDailyPowerSrcDistDataTime/`, `getHourlyPowerSrcDistDataTime/` | missing or wrong date | `views/power_distribution.py:39`, `:156` |
| `getSiteDailyConsumptionData/` | missing / text / unknown `site_id` | `views/site.py:45` |
| `getSiteHourlyConsumptionData/` | missing or wrong date | `views/site.py:290` |
| `hourlySavingData/`, `hourly/data/test` | missing or text id | `views/energy_saving.py:1349`, `:2774` |
| `listPowerSource/test/`, `submeteringSnapshot/` | text id | `views/power_distribution.py`, `views/submetering.py` |
| `snapshot/` | missing or unknown `user_id` | `views/superadmin.py:168` |

The frontend sends valid values, so users don't see these, but each one is a 500 in the logs.
Note that `@entryExit` (`wareApp/utility.py`) turns `AttributeError`, `NameError`,
`DoesNotExist` and `ValueError` into HTTP 400 ("Invalid Payload"), which hides real code bugs
(`AttributeError`, `NameError`) as bad requests. They are logged with a traceback.

## 3. Swallowed errors (medium / low)

| Where | What is lost |
|---|---|
| `dg_fuel/sessions.py:434`, `:464` | storing the provider's refuel / theft alerts: a failure leaves no log line |
| `dg_fuel/sessions.py:638` | raising the Fuel Drain alarm: a failure leaves no log line |
| `fuel_providers.py:216`, `:304`, `:357` | provider parsing steps |
| `views/gateway.py:77`, `:160` | see S4 |
| `views/superadmin.py:43` | harmless (a `.first()` cannot raise) |

Fix: keep going, but log with `logger.exception(...)`.

## 4. Data and logic seen on test (to discuss)

| # | Finding | Numbers |
|---|---|---|
| D1 | New High limit: days with 0 kWh (gateway or test server off) are counted in the 7-day normal, so the normal is lower. The limit never goes below 50 % of the baseline. Option: leave out 0-kWh days when other days have data. | 44 aisles have a 0 day in their window (e.g. site 162 HDR-1~5-OA: 4 of 7 days 0, normal 0.62 instead of 1.44); 6 aisles all 0 (limit = 50 % of baseline) |
| D2 | Meter readings going backwards (gateway diagnostic "New meter reading ... is smaller than previous"), repeated every day. Gateway / meter side. | 7 aisles: 682, 693 (site 114), 708 (116), 983 (162), 1031 (169), 655 (109), 883 (138) |
| D3 | Customer users without a `CustomerInfo` row: their dashboard's customer-details call answers 400 on every page load (panel stays empty). | 9 users (4 customers, 5 site managers); 5 failed calls on 2 Dec |
| D4 | Clean-up: 42 unused imports, about 45 unused variables (mostly in old main views), 199 `console.log` and 23 empty error handlers in the frontend. | - |

## 5. Open discussions

| ID | Item | State |
|---|---|---|
| H01 | Stored readings above 10,000 kWh (old rows, test and main) | on hold until the manager decides (new readings: rule decided 3 Dec) |
| F06 | One-time midnight check after a day change | still to do |
| F01 | Gateway health report topic | waiting for the colleague |
| F07 | Recompute past days with the spike rule | planned |
| F08 | DG fuel alert de-duplication | planned |
| F11 | Provisioning APIs need login | not started (S2) |
| N01 | Alarms 3, 4, 5 (DG Overtime, DG Fuel Low, Mains High Consumption) | types exist, no code raises them |
| H03 | Alarm e-mails by location team | built, list empty |
| H04 | Low Consumption alarm | opt-in, no site uses it |
| H02 | Main rollout | colleague's scope |
| - | New High limit rule | watch the next day-end alarms on test |
| F05 | Gmail login refused for alarm e-mails | can be closed: 56 alarm e-mails sent on test, 0 waiting |
| F10 | Merge with the colleague's code | can be closed: done (`merge-final`) |
| - | Feature tracker | last updated 20 Nov; lights, alarm 18, alarm limits, topic watcher, site settings, voltage / PF limits missing |

## Fixed on 3 Dec (user: "Yes, fix first")

Backend `20c0996d` + `a3c8aab2`, frontend `844efc1`; on the test server.

| Finding | Fix |
|---|---|
| S1-S4 open APIs | New `wareApp/api_access.py`; 37 views changed. Chart, saving, load, DG fuel and submetering APIs need a login, and a customer user (4 / 5) only gets a site of their own that is visible to them (`site_id`, `siteId`, `aisle_id`), else 403. Lists of every site (consumption / Celery pings, last entries, gateway ids, all DG alerts) are Super Admin only. Provisioning APIs need a Super Admin token or the script's key in `Authorization` equal to `PROVISIONING_API_KEY` (`.env`; not set on test, so token only there; the script points at main). `/api/customer/` needs a login and gives a customer user only their own record. |
| Kept open on purpose | login, `validateToken/`, `forgot/`, `reset/`, DG fuel provider push (`dgFuelPushInterface/`), gateway overheat mail (throttled), gateway meter events (`meter-disconnections/ingest/`), HTTP recovery upload: callers without an account. |
| Frontend | the Excel download (`DownloadExcel/`) now sends the login token; every other call already did. |
| S5 CORS | unchanged (token auth, no cookies). |
| 2. crashes | `as_id`, `parse_day`, `bad_request` in `wareApp/utility.py`; the 14 routes answer 400 / 404. Re-run of the route check as Super Admin and as a customer: 0 HTTP 500 on 405 routes. |
| 3. silent errors | DG fuel alert storing and the Fuel Drain alarm log the error with a traceback; the ping lists return nothing (not every site) for an unknown user id. `fuel_providers.py` ones kept: they skip one bad data point while parsing. |
| Section 4 (data) | not changed: to discuss. |

Tests: `wareApp/tests/test_api_access.py` (7); DG fuel graph tests now log in; 655 Django OK, 88
frontend OK. Checked on test: without a token `customer/` and `fetchAllCustomers/` answer 401, the
ping lists 403, login still answers; with the Super Admin token the dashboard, charts, Excel
download, DG fuel, submetering and the ping lists answer 200.
