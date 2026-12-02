# Site model: every field, where and how it is used

Checked 2026-12-02 against our code on `merge-final` (as on the test server) and the frontend
`main`; "filled" = sites on **main** with a value (non-empty, non-zero, or true), out of 111
(63 live). Fields marked *test only* exist only in our code (not on main yet).

Model: `wareApp/models/setup.py` `Site`, table `wareApp_site`. Paths below are under `wareApp/`.

**APIs that return Site fields as they are:**
- `POST /api/site-details/` (`views/site.py` `SiteInfo`) returns the `SiteSerializer` fields
  (`serializers.py`): site_name, is_pf_visible, is_loadGraph_visible, show_dg_mains_run_time,
  total_no_of_blocks, total_no_of_aisles, location, no_of_single_source_meters,
  no_of_dual_source_meters, site_manager, site_type, dg_fuel_system_installed,
  customer_visible_dg_fuel_data, site_manager_contact, site_manager_email,
  is_carbon_emission_visible, is_hourly_data_visible_customer, is_alarm_History_active, id,
  live_date.
- `POST /api/getCustomerSites/` (`views/customer.py` `CustomerAllSiteInfo`) returns the same
  serializer for every site of a customer.

The frontend reads them in `customer-dashboard`, `wh-metering`, `warehouse` (site page) and
`submetering`, mostly to show or hide parts of the page.

## 1. Identity and ownership

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `id` | id | 111 | everywhere | Site number in every API, topic (`/Acclivate/iOmniControl/<site>/...`), alarm and reading. |
| `customer` | FK User | 111 | `views/customer.py`, `views/superadmin.py`, `alarm_feed.py`, `mqtt/fire_alarm.py`, `provisioning.py` | Which customer owns the site: customer site lists and totals, Super Admin customer table, alarm grouping by customer, fire alarm e-mails. A site manager user sees the sites in `CustomerSiteManager.associated_site` instead. |
| `site_name` | text 50 | 111 | about 30 files | Shown on every page, in alarm e-mails and alarm tables, logs, admin. |
| `site_type` | 1-5 | 111 | `models/cleaning.py`, `views/site.py` `SiteApiBasedOnSiteType`, `views/customer.py`, `views/energy_saving.py`, `views/gateway.py`, `provisioning.py`; frontend `dialog-switchdash`, `wh-metering` | 1 WH metering, 2 energy saving, 3 fire, 4 FEMS, 5 sub-metering. Decides which dashboard opens, the 10,000 kWh cap (types 2, 5) and garbage limit, spike-hour rules, the customer saving totals (type 2 only), and the "switch to the WH metering / saving site" button. |
| `location` | text 250 | 106 | `mqtt/services/alarm_policy.py` `site_location`, `sendmail.py`, `views/fire.py`, `views/gateway.py`, serializer | Shown on pages and in e-mails; **picks the ground team** that gets alarm e-mails (`LOCATION_TEAMS` words matched in location + name, `mqtt/services/alarm_recipients.py`). |

## 2. Live, saving dates and visibility

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `is_live` | yes/no | 63 | `views/energy_saving.py`, `views/submetering.py`, `views/superadmin.py`, `views/gateway.py`, `mqtt/services/alarm_sites.py`, `aisle_limits.py`, `baseline_setup.py` | The real "site is in service" switch: Super Admin totals count live sites only; customer users (types 4, 5) see a site's readings only when it is live and from its live date; Consumption Spike and gateway / meter outage alarms are checked for live sites (and aisles shown under one); the alarm limits job runs on live sites. Set by the automatic baseline. |
| `live_date` | date-time | 102 | `views/energy_saving.py`, `views/submetering.py`, `views/customer.py`, `provisioning.py` (set to now), `baseline_setup.py` | Customer users see readings and saving **from this day**; snapshot totals start here when `baseline_date` is empty. Automatic baseline: the date given, else kept, else the baseline start (test only). |
| `baseline_date` | date-time | 46 | `views/customer.py`, `views/energy_saving.py`, `baseline_setup.py` | Customer page saving and consumption totals count from this day (else from `live_date`). Set by the automatic baseline to the baseline start. |
| `is_visible` | yes/no | 19 (main), all (test) | `site_visibility.py`; `views/customer.py` (`getCustomerSites/`, `customerSnapShotEnergySavingApi/`, `alarmListOnCustomerPage/`, `getCustAlarmGraph/`), `views/site.py` (`switchSiteDashboard/`, `site-details/`); `baseline_setup.py` | **Enforced since 2026-12-02 (test only):** Customer (4) and Customer Site Manager (5) users don't see a site with `is_visible` false: left out of their site list, totals, alarm list / graph and site switch; its details answer 404. Super Admin / Aviconn users see all. Default true; migration 0124 set every empty value to true. On main it was never used (40 live sites empty; only echoed by two monitoring APIs). Set with "Visible to customer users" in the automatic baseline. |
| `is_active` | yes/no | 25 | **no code reads it** | Unused on the site. (The aisle's `AisleGroup.is_active` is the one that matters: baseline and saving are worked out only for active aisles; the automatic baseline sets it for the ticked aisles.) |

## 3. Site details shown on the site page

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `site_manager`, `site_manager_contact`, `site_manager_email` | text 50 | 62 / 58 / 45 | serializer; frontend `customer-dashboard`, `wh-metering`; `baseline_setup.py` | Shown in the site and customer details. Set (optional) by the automatic baseline. Not used for e-mails. |
| `total_no_of_aisles` | number | 1 (main), all (test) | serializer; frontend `wh-metering`; `aisle_limits.py` | Shown in the WH-metering site details. **Counted automatically** on test (aisles shown under the site). |
| `total_no_of_blocks` | number | 1 | serializer; frontend `wh-metering` | Shown in the WH-metering site details only. |
| `no_of_single_source_meters`, `no_of_dual_source_meters` | number | 1 / 3 | serializer; frontend `wh-metering` | Shown in the WH-metering site details only. |

## 4. What the dashboard shows

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `is_loadGraph_visible` | yes/no | 13 | `load_data/handler.py`, `load_data/batch.py`; serializer; frontend `customer-dashboard` | Shows the load graph; the monthly min / max load is kept only for these sites (raw LoadData is stored for every site). |
| `is_pf_visible` | yes/no | 11 | `mqtt/load.py` `_pf_thresholds`; serializer; frontend `customer-dashboard` | Shows the PF table; without an alarm setting, the PF alarm is checked only for these sites (with the site PF thresholds). |
| `show_dg_mains_run_time` | yes/no | 9 | serializer; frontend `customer-dashboard`, `wh-metering` | Shows the DG / mains run time section. |
| `is_carbon_emission_visible` | yes/no | 0 | `views/customer.py`, `views/energy_saving.py`; serializer; frontend `warehouse`, `customer-dashboard`, `submetering` | Shows "carbon saved" (= energy saved x `carbon_emission_value`). No site has it on. |
| `carbon_emission_value` | number | 2 | `views/customer.py`, `views/energy_saving.py` | kg CO2 per kWh used for "carbon saved". |
| `is_hourly_data_visible_customer` | yes/no | 0 | serializer; frontend `customer-dashboard` | Lets customer users open hourly data. No site has it on. |
| `is_alarm_History_active` | yes/no | 1 | serializer only | Returned to the frontend; no screen uses it. |

## 5. Consumption alarm settings

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `nl_operation_hours`, `nl_operation_start_time`, `nl_operation_end_time` | hours, times | test only | `mqtt/services/baseline.py` `effective_hours`, `consumption_alarms.py` `operation_hours_check`, `light_capacity.py`, `baseline_setup.py` | NL aisles: hourly baseline = daily / these hours; Operation Hours Increased alarm (active hours outside the window); lights' expected units. Asked in the automatic baseline. |
| `high_consumption_units` | kWh/day | test only | `consumption_alarms.py` `high_legacy` | Site-wide High Consumption limit; used only when the aisle has no own limit (`AisleGroup.high_consumption_units`). |
| `bypass_consumption_units` | kWh/day | test only | `consumption_alarms.py` `_bypass_threshold` | Site-wide Bypassed limit; else Bypassed = the aisle's baseline. |
| `high_consumption_baseline_percent` | % | test only | `consumption_alarms.py` `_high_percent` | High = baseline x this % (default 75) when there is no aisle or site limit. |
| `high_consumption_gap_percent` | % | test only | `aisle_limits.py` | Aisle High limit = normal + this % of (baseline - normal) (default 50; replaced `high_consumption_avg_percent` 3 Dec, migration 0125). |
| `limits_sample_days` | 5-7 | test only | `aisle_limits.py` | Days after the baseline date averaged for the aisle limits (default 7). |
| `light_buffer_percent`, `light_buffer_manual` | %, yes/no | test only | `light_capacity.py`, `aisle_limits.py`, `views/lights.py`, `baseline_setup.py` | Buffer on top of the lights' units for the max possible units; worked out from the post-live days unless typed (manual). |
| `min_threshold_value` | % | 3 | `consumption_alarms.py` `low_auto` | Low Consumption alarm: below baseline less this % (no setting -> 90 %). |
| `max_threshold_value` | number | 3 | **no code** | Unused. |

## 6. Voltage and PF limits

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `show_voltage_alarms` | yes/no | 0 (main), all 116 (test) | `mqtt/load.py` `_voltage_thresholds` | Without an alarm setting, High / Low Voltage are checked only when this is on. **On for every site on test since 2026-12-02.** |
| `r/y/b_phase_voltage_threshold_max`, `..._min` (6) | volts | 1 (main), all 116 (test) | `mqtt/load.py` `_site_phase_thresholds` (names built in code) | Per-phase voltage limits, used when there is no alarm setting (and `show_voltage_alarms` on) or a Manual setting without a typed value. **Test: standard 253 V max / 207 V min (230 V +/- 10 %) on every site.** Only readings outside the limit are saved (`SiteLoadParameters`); the alarm needs 5 in a row per site / source / meter (a reading inside the limit or a 30-minute gap starts again). Before 2026-12-02 every packet was saved twice. Django admin only. |
| `r/y/b_phase_pf_threshold` (3) | PF | 5 (main), all 116 (test) | `mqtt/load.py` `_pf_thresholds` | Per-phase PF limits. **Test: 0.9 on every site.** Without an alarm setting, checked where the limits are set (since 2026-12-02; before, only with `is_pf_visible`, which also shows the PF table). The size of the PF counts (export meters report a negative PF). Django admin only. |

## 7. DG fuel

| Field | Type | Filled | Where | How it is used |
|---|---|---|---|---|
| `dg_fuel_system_installed` | yes/no | 10 | serializer; frontend `customer-dashboard`, `wh-metering` | Shows the DG fuel section. |
| `customer_visible_dg_fuel_data` | yes/no | 10 | serializer; frontend | Lets customer users see DG fuel data. |
| `customer_dg_fuel_visible_date` | date-time | 10 | **no code** | Unused (meant: customers see fuel data from this date). |
| `partner_dg_provider` | text 32 | 10 | `dg_fuel/sessions.py`, `dg_fuel/collection.py`, `views/dg_fuel.py` | Fuel provider of the site (LocoNav / Roadcast) when the aisle has none. |
| `partner_dg_fuel_id` | text 50 | 10 | `dg_fuel/collection.py`, `dg_fuel/sessions.py`, `views/dg_fuel.py` | Vehicle / device id at the provider, when the aisle has none. |
| `dg_fuel_tank_capacity` | litres | 1 | `dg_fuel/sessions.py` `attempt_fetch_for_unit` | Tank size for fuel level / percent. |
| `dg_fuel_minimum_level` | litres | 1 | **no code** | Unused (the DG Fuel Low alarm is not raised by any code). |
| `dg_overtime` | hours | 0 | **no code** | Unused (DG Overtime alarm not raised). |

## 8. Never filled, not read

| Field | Filled | Note |
|---|---|---|
| `current_baseline`, `consumed_energy`, `total_energy_saved`, `avg_saving`, `max_saving`, `min_saving` | 0 | The Super Admin page works these out from the readings each time (local variables with the same names in `views/superadmin.py`); the columns stay empty. |
| `per_unit_cost`, `genset_unit_rate` | 2 | No code; could give "money saved" (kWh saved x cost). |

## Open points

1. Done 2026-12-02: `is_visible` is enforced for customer users (see the table above).
2. `is_active` (site), `max_threshold_value`, `customer_dg_fuel_visible_date`,
   `dg_fuel_minimum_level`, `dg_overtime` and the six empty totals are unused: keep or remove.
3. Voltage / PF limits can only be entered in Django admin.
