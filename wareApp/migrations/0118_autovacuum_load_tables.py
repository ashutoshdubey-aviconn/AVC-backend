from django.db import migrations


# Per-table autovacuum for the big telemetry tables (2026-11-27, see
# docs/operations/DB_TUNING_2026-11-27.md).
#
# They only grow (retention is intentional), so with the server default
# (vacuum after 20 % new rows) autovacuum ran about once a month on test
# (rawloaddata: 7.6 M inserts needed; last run 3 Oct). Small, frequent runs keep
# the visibility map current (index-only scans stay index-only) and spread the
# freeze work. HourlySiteReading is also updated (consumption batch, spreads),
# so its dead rows (488 k on test) are cleaned after 1 % instead of 5 %.
#
# ALTER TABLE ... SET (...) takes a ShareUpdateExclusive lock: inserts and
# updates keep running. Settings only; no data is touched.
APPEND_ONLY = (
    "wareApp_rawloaddata",
    "wareApp_mainsdgloaddata",
    "wareApp_hourlyloaddata",
    "wareApp_dgfuelconsumptiondata",
)
UPDATED = ("wareApp_hourlysitereading",)

INSERT_OPTIONS = ("autovacuum_vacuum_insert_scale_factor", "autovacuum_vacuum_insert_threshold")
UPDATE_OPTIONS = ("autovacuum_vacuum_scale_factor",)


def _tables(cursor, names):
    cursor.execute("select relname from pg_class where relkind in ('r', 'p') and relname = any(%s)", [list(names)])
    return [name for (name,) in cursor.fetchall()]


def apply_settings(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '15s'")
        for table in _tables(cursor, APPEND_ONLY + UPDATED):
            options = "autovacuum_vacuum_insert_scale_factor = 0.01, autovacuum_vacuum_insert_threshold = 10000"
            if table in UPDATED:
                options += ", autovacuum_vacuum_scale_factor = 0.01"
            cursor.execute(f'ALTER TABLE "{table}" SET ({options})')


def reset_settings(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for table in _tables(cursor, APPEND_ONLY + UPDATED):
            cursor.execute(f'ALTER TABLE "{table}" RESET ({", ".join(INSERT_OPTIONS + UPDATE_OPTIONS)})')


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ("wareApp", "0117_alarm_names_plain_english"),
    ]

    operations = [
        migrations.RunPython(apply_settings, reset_settings),
    ]
