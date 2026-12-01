# HTTP recovery (server side): review of the old code

Reviewed 2026-12-01. Nothing was changed; this is the issue list only.

Code reviewed: `wareApp/recovery/` (`views.py`, `processor.py`, `service.py`, `urls.py`), written July 2026
(phase 1 `0efe2606`, V1 `5b18227c`, V1.1 `b735df04`, v2 `8e8df9c2`), plus the M5 status calls added on 18 Oct (`94f79cd0`).
It was compared with the MQTT hourly recovery (`wareApp/mqtt/hourly_consumption_recovery.py`), which writes the
same table.

Endpoint: `POST /api/v1/recovery/upload/` with body
`{"Recovery Payload": [topic, site_id, gateway_id, {leg_id: {"YYYY-MM-DD": {"HH:MM": kWh | "ERROR404"}}}]}`.

How the findings were checked: by reading the code, and the ones marked *checked* also with a scratch Django test
against the local database (`.work/recovery_review/test_http_recovery_review.py`, not part of the repo tests).
Whether gateways use this endpoint on test or main was not checked (test server did not answer SSH on 1 Dec).

## Issues

| # | Severity | Issue | Effect | How MQTT recovery does it |
|---|---|---|---|---|
| 1 | High | **Open endpoint**: no login, no token, no rate limit, no size limit (`authentication_classes = []`, `permission_classes = []`, `throttle_classes = []`). *Checked*: an upload with no login returns 200 and writes rows. | Anyone who can reach the server can overwrite the hourly and daily consumption of any site by sending its site id. | Only gateways on the broker can publish. |
| 2 | High | **Hourly baseline and saving not written.** Only `unit_consumption` is set; the baseline block is commented out. *Checked*: a new hour gets baseline 0 and saving 0 (MQTT gives 10 and 5 for the same hour). When an existing hour is updated, its old baseline and saving stay while the consumption changes. | Hourly saving charts show 0 (or a wrong value) for every hour that came in over HTTP. | Hourly baseline from `BaselineMemo`, saving = baseline − consumption (active aisles). |
| 3 | High | **Consumption Spike Spread hours are overwritten.** | A spread the user applied is undone by the next HTTP upload of those hours. | Spread hours are left as they are (decided 2026-11-20). |
| 4 | High | **`loadRuntime` returns success but stores nothing** (`"Runtime recovery placeholder"`, `status: True`). `dailyConsumption` is not supported (`Unknown Recovery Type`). *Checked.* | The gateway is told runtime recovery worked, so that data is lost; Sync / Recovery Status never sees it. | MQTT has handlers for hourly, daily and runtime recovery. |
| 5 | Medium | **Every reply is HTTP 200**, also when `status` is False. Per-hour `try/except` inside `@transaction.atomic` without a savepoint: after one database error every later query fails. *Checked*: a database error on the 2nd hour gives 200 with "current transaction is aborted", and the whole upload is rolled back. | The gateway cannot tell a failed upload from a good one by the HTTP code and may not send it again. | Database errors are raised so the task is retried; other failures go to dead letters. |
| 6 | Medium | **No dead letters.** Unknown aisle, bad hour or bad value is only counted in `failed` and logged. | Failed uploads cannot be replayed (`replay_dead_letters` does not see them). | `record_dead_letter("recovery/hourlyConsumption", ...)`. |
| 7 | Medium | **Alarms not re-checked** for the days that changed. | A day fixed by HTTP recovery keeps (or misses) its daily consumption alarms. | `evaluate_days()` for the changed days (last 7 days). |
| 8 | Medium | **Daily baseline fallback** in `update_daily_from_hourly`: when no baseline covers the day it takes the newest baseline (`.last()`), whatever its dates. | The daily baseline and saving of a day can come from a baseline meant for another period. | `BaselineMemo`: no baseline for the day → 0 and a "baseline missing" warning. |
| 9 | Medium | **Slow for big uploads**: work is done inside the web request, 2 queries per hour (`update_or_create`) plus baseline queries per day. | A recovery of several weeks can run into the gunicorn / nginx timeout; the gateway then gets an error although rows may be written. | One range query and bulk insert / update in a Celery task (336 ms → 0.6 ms for 662 hours). |
| 10 | Medium | **Re-sent uploads rewrite everything**: every hour is saved again and counted as `updated`, and the daily rows are rewritten. | Extra writes; the counts in the reply and log do not show what really changed. | Unchanged hours are skipped (`unchanged=` in the log). |
| 11 | Low | The dispatcher's `except` returns the full Python **traceback** in the reply. | Internal code paths are shown to the caller. | Not sent anywhere. |
| 12 | Low | **Weak payload checks**: the body is a positional list; the type of the 4th element, the hour format and the values are not checked before writing. *Checked*: a string instead of the dictionary gives 200 with an `AttributeError` text. | Errors only show up as text in a 200 reply. | Parser raises a clear error → dead letter. |
| 13 | Low | `GW_total_cumulative` (5th element of the payload) is ignored. | The gateway's own total cannot be compared with the stored hours. | Same (not used). |
| 14 | Low | **Dead code**: ~200 commented lines (old `process_hourly`), the commented baseline block, `RecoveryService` in `service.py` (never called, every method `pass`), `logger` defined twice, `aisle_group_active` set but not used. | Harder to read; looks like a second, unused implementation. | – |
| 15 | Low | **No tests** for the HTTP path (`test_recovery_status.py` covers the status service only). | Changes to the shared rules (cap, spike hours, spread) are not checked for HTTP. | `test_hourly_consumption_recovery.py` and others. |
| 16 | Low | **Scripts point at a wrong URL / body**: `scripts/mqtt/recovery_bridge.py` posts to `/api/recovery/upload/` (404; the route is `/api/v1/recovery/upload/`) with `{"topic", "payload"}` instead of `"Recovery Payload"`. `scripts/spam_recovery.py` and `scripts/test_recovery_coalesce.py` default to the same old path. | The bridge script as written cannot deliver a recovery; the other two need `RECOVERY_UPLOAD_PATH` set. | – |

## Checked and fine

- 10,000 kWh cap: applied by the model's `save()` (*checked*: 20,000 kWh on a saving site stored as 0).
- Spike hours above the whole daily baseline are left out of the day total (`hour_counts_in_day`).
- Unknown site → 404 `Invalid Site`.
- Sync / Recovery Status is recorded for hourly uploads (M5, 18 Oct).

## Suggested order if it is fixed

1. Issue 1 (token per gateway or the existing API token + throttle + body size limit).
2. Issues 2, 3, 7, 8, 10, 9: let HTTP hourly uploads call the same code as MQTT hourly recovery
   (`handle_hourly_consumption_recovery_message` logic with a dictionary parser), ideally through the same Celery task.
3. Issues 4, 5, 6: real runtime / daily handling or a clear "not supported" error; proper HTTP codes; dead letters.
4. Issues 11–16: clean-up, tests, scripts.

None of this is approved yet; nothing is deployed.
