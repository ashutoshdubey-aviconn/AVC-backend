from django.db import migrations


# DailySiteReading: vacuum after 1 % dead / new rows instead of 5 % / 20 % (2026-11-27, see
# docs/operations/DB_TUNING_2026-11-27.md). Today's rows are updated all day, so with the
# defaults autovacuum last ran on 3 Nov on test and the dashboards' totals (index-only scans on
# the indexes of 0120) still read 22 k table rows for a year; after a vacuum 0 (118 -> 57 ms).
# Settings only, ShareUpdateExclusive lock (reads and writes keep running).
TABLE = "wareApp_dailysitereading"
OPTIONS = ("autovacuum_vacuum_scale_factor", "autovacuum_vacuum_insert_scale_factor")


def apply_settings(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '15s'")
        cursor.execute(
            f'ALTER TABLE "{TABLE}" SET (autovacuum_vacuum_scale_factor = 0.01, '
            "autovacuum_vacuum_insert_scale_factor = 0.01)"
        )


def reset_settings(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f'ALTER TABLE "{TABLE}" RESET ({", ".join(OPTIONS)})')


class Migration(migrations.Migration):
    dependencies = [
        ("wareApp", "0120_daily_covering_indexes"),
    ]

    operations = [
        migrations.RunPython(apply_settings, reset_settings),
    ]
