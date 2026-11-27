"""Covering indexes for DailySiteReading totals (2026-11-27, docs/operations/DB_TUNING_2026-11-27.md).

The saving / consumption sums of the customer and site dashboards filter by site (or aisle
leg) and a period. With only (site, leg, date) PostgreSQL stepped through every leg of each
site and read the table rows (customer saving by day: 1.3 s cold, 118 ms warm for a year on
test); by leg it read the whole table. The new indexes carry the summed columns (INCLUDE),
so these sums are index-only scans. The single-column site index is covered and dropped.

CONCURRENTLY: no table lock (hence atomic = False).
"""

import django.db.models.deletion
from django.db import migrations, models

TABLE = "wareApp_dailysitereading"
NEW = (
    ("idx_daily_site_date", '("associated_Site_id", "reading_for") '
     'INCLUDE ("leg_id", "unit_consumption", "energy_saved", "daily_baseline_value", "is_visible")'),
    ("idx_daily_leg_date", '("leg_id", "reading_for") '
     'INCLUDE ("unit_consumption", "energy_saved", "daily_baseline_value", "is_visible")'),
)
OLD = ("associated_Site_id", "wareApp_dailysitereading_associated_Site_id_2d305724")

SINGLE_ON_COLUMN = """
select c.relname from pg_index x
join pg_class c on c.oid = x.indexrelid
join pg_class t on t.oid = x.indrelid
join pg_attribute a on a.attrelid = t.oid and a.attnum = x.indkey[0]
where t.relname = %s and a.attname = %s and x.indnkeyatts = 1 and x.indnatts = 1 and not x.indisunique
"""


def _valid(cursor, name):
    cursor.execute("select indisvalid from pg_index where indexrelid = to_regclass(%s)", [f'"{name}"'])
    row = cursor.fetchone()
    return bool(row and row[0])


def forward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for name, definition in NEW:
            if not _valid(cursor, name):
                cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')
                cursor.execute(f'CREATE INDEX CONCURRENTLY "{name}" ON "{TABLE}" {definition}')
        if _valid(cursor, "idx_daily_site_date"):
            cursor.execute(SINGLE_ON_COLUMN, [TABLE, OLD[0]])
            for (name,) in cursor.fetchall():
                cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')


def backward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{OLD[1]}" ON "{TABLE}" ("{OLD[0]}")')
        for name, _ in NEW:
            cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("wareApp", "0119_load_time_indexes"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(forward, backward)],
            state_operations=[
                migrations.AlterField(
                    model_name="dailysitereading",
                    name="associated_Site",
                    field=models.ForeignKey(
                        blank=True, db_index=False, null=True,
                        on_delete=django.db.models.deletion.CASCADE, to="wareApp.site",
                    ),
                ),
                migrations.AddIndex(
                    model_name="dailysitereading",
                    index=models.Index(
                        fields=["associated_Site", "reading_for"], name="idx_daily_site_date",
                        include=["leg_id", "unit_consumption", "energy_saved", "daily_baseline_value", "is_visible"],
                    ),
                ),
                migrations.AddIndex(
                    model_name="dailysitereading",
                    index=models.Index(
                        fields=["leg_id", "reading_for"], name="idx_daily_leg_date",
                        include=["unit_consumption", "energy_saved", "daily_baseline_value", "is_visible"],
                    ),
                ),
            ],
        ),
    ]
