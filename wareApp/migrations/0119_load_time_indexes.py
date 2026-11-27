"""Time indexes on the load tables (2026-11-27, docs/operations/DB_TUNING_2026-11-27.md).

1. MainsDgLoadData was indexed by site_id and aisle_group_id alone, so "one aisle, one day"
   (load page, views/load.py) read every row of the aisle and filtered by time: 16.9 s on test
   for 890 rows; "one site, 31 days" 1.1 s. It now has (site_id, created) and
   (aisle_group_id, created), as RawLoadData / HourlyLoadData already have; the two single
   column indexes are then covered and dropped (only where the composite exists).
2. BRIN indexes on `created` of RawLoadData, HourlyLoadData and MainsDgLoadData for filters on
   time alone (history backup script, monitoring, checks), which had no index (e.g. "raw rows in
   the last 10 minutes" 12.5 s). Rows are stored in time order (correlation 0.97-1.0 on test),
   so a BRIN index of a few hundred kB is enough. Not on DgFuelConsumptionData (correlation 0.2).

CONCURRENTLY: no table lock while building or dropping (hence atomic = False).
"""

import django.contrib.postgres.indexes
import django.db.models.deletion
from django.db import migrations, models

BTREE = (
    ("wareApp_mainsdgloaddata", "idx_mainsdg_site_created", ("site_id", "created")),
    ("wareApp_mainsdgloaddata", "idx_mainsdg_aisle_created", ("aisle_group_id", "created")),
)
BRIN = (
    ("wareApp_rawloaddata", "brin_rawload_created"),
    ("wareApp_hourlyloaddata", "brin_hourlyload_created"),
    ("wareApp_mainsdgloaddata", "brin_mainsdg_created"),
)
# Single-column indexes made redundant by BTREE: (table, column, Django's name).
SINGLE = (
    ("wareApp_mainsdgloaddata", "site_id", "wareApp_mainsdgloaddata_site_id_ab628c73"),
    ("wareApp_mainsdgloaddata", "aisle_group_id", "wareApp_mainsdgloaddata_aisle_group_id_2f2609d9"),
)

# Single-column, non-unique indexes on a column (names may differ between databases).
SINGLE_ON_COLUMN = """
select c.relname from pg_index x
join pg_class c on c.oid = x.indexrelid
join pg_class t on t.oid = x.indrelid
join pg_attribute a on a.attrelid = t.oid and a.attnum = x.indkey[0]
where t.relname = %s and a.attname = %s and x.indnkeyatts = 1 and not x.indisunique
  and c.relam = (select oid from pg_am where amname = 'btree')
"""


def _valid(cursor, name):
    cursor.execute("select indisvalid from pg_index where indexrelid = to_regclass(%s)", [f'"{name}"'])
    row = cursor.fetchone()
    return bool(row and row[0])


def forward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for table, name, columns in BTREE:
            if not _valid(cursor, name):
                cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')  # a failed earlier build
                cols = ", ".join(f'"{c}"' for c in columns)
                cursor.execute(f'CREATE INDEX CONCURRENTLY "{name}" ON "{table}" ({cols})')
        for table, name in BRIN:
            if not _valid(cursor, name):
                cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')
                cursor.execute(
                    f'CREATE INDEX CONCURRENTLY "{name}" ON "{table}" USING brin ("created") '
                    "WITH (pages_per_range = 32)"
                )
        for table, column, _ in SINGLE:
            covering = next(n for t, n, cols in BTREE if t == table and cols[0] == column)
            if not _valid(cursor, covering):
                continue
            cursor.execute(SINGLE_ON_COLUMN, [table, column])
            for (name,) in cursor.fetchall():
                cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')


def backward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for table, column, name in SINGLE:
            cursor.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON "{table}" ("{column}")')
        for _, name, _ in BTREE:
            cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')
        for _, name in BRIN:
            cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')


def fk(to):
    return models.ForeignKey(
        blank=True, db_constraint=False, db_index=False, null=True,
        on_delete=django.db.models.deletion.CASCADE, to=to,
    )


def brin(name):
    return django.contrib.postgres.indexes.BrinIndex(fields=["created"], name=name, pages_per_range=32)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("wareApp", "0118_autovacuum_load_tables"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(forward, backward)],
            state_operations=[
                migrations.AlterField(model_name="mainsdgloaddata", name="aisle_group", field=fk("wareApp.aislegroup")),
                migrations.AlterField(model_name="mainsdgloaddata", name="site", field=fk("wareApp.site")),
                migrations.AddIndex(
                    model_name="mainsdgloaddata",
                    index=models.Index(fields=["site", "created"], name="idx_mainsdg_site_created"),
                ),
                migrations.AddIndex(
                    model_name="mainsdgloaddata",
                    index=models.Index(fields=["aisle_group", "created"], name="idx_mainsdg_aisle_created"),
                ),
                migrations.AddIndex(model_name="rawloaddata", index=brin("brin_rawload_created")),
                migrations.AddIndex(model_name="hourlyloaddata", index=brin("brin_hourlyload_created")),
                migrations.AddIndex(model_name="mainsdgloaddata", index=brin("brin_mainsdg_created")),
            ],
        ),
    ]
