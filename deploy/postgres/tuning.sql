-- PostgreSQL server settings of the test server (2026-11-06 and 2026-11-27).
-- Details and measurements: docs/operations/DB_TUNING_2026-11-27.md and DB_OPTIMIZATION_2026-11-06.md.
--
-- Every setting here takes effect with a reload (no restart). Run as the postgres superuser:
--   sudo -u postgres psql -d warehouse -f deploy/postgres/tuning.sql
-- Back up first:  sudo cp "$(sudo -u postgres psql -XAt -c 'show data_directory')/postgresql.auto.conf" <backup>
-- Undo one:       ALTER SYSTEM RESET <name>; SELECT pg_reload_conf();
-- Main: not applied (main rollout not permitted).

\set ON_ERROR_STOP 1

-- 2026-11-06: planner costs for an SSD; no JIT compile for short queries.
ALTER SYSTEM SET random_page_cost = 1.1;
ALTER SYSTEM SET effective_io_concurrency = 200;
ALTER SYSTEM SET jit = off;

-- 2026-11-27 #2: find slow queries. Statements over 500 ms are logged; plans of those over 1 s
-- (auto_explain, loaded per session, so no restart); lock waits, temp files, long autovacuums.
ALTER SYSTEM SET log_min_duration_statement = '500ms';
ALTER SYSTEM SET track_io_timing = on;
ALTER SYSTEM SET log_lock_waits = on;
ALTER SYSTEM SET log_temp_files = 0;
ALTER SYSTEM SET log_autovacuum_min_duration = '10s';
ALTER SYSTEM SET session_preload_libraries = 'auto_explain';
LOAD 'auto_explain';
ALTER SYSTEM SET auto_explain.log_min_duration = '1s';
ALTER SYSTEM SET auto_explain.log_format = 'text';
ALTER SYSTEM SET auto_explain.log_nested_statements = on;

-- 2026-11-27 #8: memory for vacuum / index builds; fewer checkpoints (all were timed, every
-- 5 min); background writer does more of the writing instead of the backends.
-- Per-table autovacuum of the big tables: migration 0118 (not here).
ALTER SYSTEM SET maintenance_work_mem = '512MB';
ALTER SYSTEM SET checkpoint_timeout = '15min';
ALTER SYSTEM SET max_wal_size = '2GB';
ALTER SYSTEM SET bgwriter_lru_maxpages = 400;

-- 2026-11-27 #9: a forgotten open transaction is ended after 10 min (it holds locks and stops
-- vacuum); a query whose client has gone (e.g. gunicorn killed the worker) is stopped within
-- 10 s. Web requests also get statement_timeout 55s (gunicorn drop-in, not here).
ALTER SYSTEM SET idle_in_transaction_session_timeout = '10min';
ALTER SYSTEM SET client_connection_check_interval = '10s';

SELECT pg_reload_conf();
