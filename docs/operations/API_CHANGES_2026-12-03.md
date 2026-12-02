# APIs changed on 2026-12-03

User request: list every API changed today. All on the test server (backend `20c0996d`,
`a3c8aab2`; frontend `844efc1`); main not deployed. Background: the code review
([CODE_REVIEW_2026-12-03.md](CODE_REVIEW_2026-12-03.md)).

## Who may call them, and bad input

54 routes. "Login needed" APIs answer 401 without a token; a customer user (types 4 / 5)
asking for another customer's or a hidden site gets 403. Rules: `wareApp/api_access.py`.

| API | Area | Change |
|---|---|---|
| `/api/customer/` | Customer | Login needed; a customer sees only their own record |
| `/api/getPowerSrcDistData/` | Power | Login needed; customer users only their own visible sites |
| `/api/savingMonthly/` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/hourlySavingData/` | Energy saving | Login needed; customer users only their own visible sites; bad id / date -> 400 (was 500) |
| `/api/savingMonthlyTrend/` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/fetchAllCustomers/` | Provisioning | Super Admin login or provisioning key |
| `/api/createCustomer/` | Provisioning | Super Admin login or provisioning key |
| `/api/createSite/` | Provisioning | Super Admin login or provisioning key |
| `/api/allSitesList/` | Provisioning | Super Admin login or provisioning key |
| `/api/createAisleGroups/` | Provisioning | Super Admin login or provisioning key |
| `/api/fetchAisleGroups/` | Provisioning | Super Admin login or provisioning key |
| `/api/createHomeGatewayId/` | Provisioning | Super Admin login or provisioning key |
| `/api/fetchParticularCustomer/` | Provisioning | Super Admin login or provisioning key |
| `/api/fetchLastRsshPort/` | Provisioning | Super Admin login or provisioning key |
| `/api/DownloadExcel/` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/dailyLoadGraph/` | Load data | Login needed; customer users only their own visible sites |
| `/api/dgFuelAlerts/` | DG fuel | Super Admin only |
| `/api/dgFuelConsumptionData_test/` | DG fuel | Login needed; customer users only their own visible sites |
| `/api/dgFuelConsumptionData/` | DG fuel | Login needed; customer users only their own visible sites |
| `/api/fetchDGFuelDataCustomeRange/` | DG fuel | Login needed; customer users only their own visible sites |
| `/api/dgFuelDataExcelExport/` | DG fuel | Login needed; customer users only their own visible sites |
| `/api/submeteringSnapshot/` | Submetering | Login needed; customer users only their own visible sites; bad id / date -> 400 (was 500) |
| `/api/subMeteringMonthlyTrend/` | Submetering | Login needed; customer users only their own visible sites |
| `/api/submeterMonthlyTrend_test` | Submetering | Login needed; customer users only their own visible sites |
| `/api/newSubMeteringMonthlyTrend/` | Submetering | Login needed; customer users only their own visible sites |
| `/api/submeteringMonthlyBarChart/` | Submetering | Login needed; customer users only their own visible sites |
| `/api/dgFuelMonthlyTrend/` | DG fuel | Login needed; customer users only their own visible sites |
| `/api/dailyData_test/` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/dataConsExcelTest/` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/power-distribution/test/` | Power | Login needed; customer users only their own visible sites |
| `/api/listPowerSource/test/` | Power | Login needed; customer users only their own visible sites; bad id / date -> 400 (was 500) |
| `/api/loadData/test/` | Load data | Login needed; customer users only their own visible sites |
| `/api/loadDataPowerSource/test` | Load data | Login needed; customer users only their own visible sites |
| `/api/liveLoadData/test` | Load data | Login needed; customer users only their own visible sites |
| `/api/fuel-data-trend-test` | DG fuel | Login needed; customer users only their own visible sites |
| `/api/loadDataExcel/test` | Load data | Login needed; customer users only their own visible sites |
| `/api/monthly/data/test` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/hourly/data/test` | Energy saving | Login needed; customer users only their own visible sites; bad id / date -> 400 (was 500) |
| `/api/download/excel/test` | Energy saving | Login needed; customer users only their own visible sites |
| `/api/siteConsumptionPingsMosquitto/` | Gateway | Super Admin only |
| `/api/siteCeleryPings/` | Gateway | Super Admin only |
| `/api/fetchHomeGatewayId/` | Provisioning | Super Admin login or provisioning key |
| `/api/sitesWithAisleGroupsLastEntries/` | Gateway | Super Admin only |
| `/api/alarmList/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/baselineSetup/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/consumptionSpikeSpread/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/gateway-status/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/getDailyPowerSrcDistData/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/getDailyPowerSrcDistDataTime/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/getHourlyPowerSrcDistDataTime/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/getSiteDailyConsumptionData/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/getSiteHourlyConsumptionData/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/meter-disconnections/` | - | Bad id / date -> 400 / 404 (was 500) |
| `/api/snapshot/` | - | Bad id / date -> 400 / 404 (was 500) |

Frontend: the Excel download (`DownloadExcel/`) now sends the login token.

Kept open on purpose (callers without an account): `login/`, `validateToken/`, `forgot/`,
`reset/`, `dgFuelPushInterface/` (DG fuel provider), `temp/dispatch/mail/` (gateway overheat,
throttled), `meter-disconnections/ingest/` (gateway meter events), `v1/recovery/upload/`
(HTTP recovery).

## Not an API change, same day

- DG fuel: a failure storing provider refuel / theft alerts or raising Fuel Drain is now logged.
- `siteConsumptionPingsMosquitto/`, `siteCeleryPings/`: an unknown user id gives nothing (it
  gave every site).
- High Consumption limit: days with 0 kWh are skipped in the 7-day normal (see
  [Site settings and alarm limits](../consumption/SITE_SETTINGS_AND_ALARM_LIMITS.md)).

## Origin labels in `wareApp/views` (user request)

The API classes carry an `Origin: Ashu` line only where we worked on them: DG fuel
(`views/dg_fuel.py`, DG fuel helpers in `views/common.py`), load data (`views/load.py`,
`getSiteCurrLoadInfo/`), the hourly site reading API (`hourlyConsumption`), the recovery folder
(`wareApp/recovery`), and the seven APIs that exist only in this branch: `alarmLimits/`,
`alarmSettings/`, `consumptionSpikeSpread/`, `aisleLights/`, `baselineSetup/`, `syncStatus/`,
`recoveryHistory/` (110 labels). Every other API has no Origin line: the "main" and the
colleague's labels (215 lines) and the colleague attribution comments were removed (user request,
same day; first they had been relabelled "main", then removed).
