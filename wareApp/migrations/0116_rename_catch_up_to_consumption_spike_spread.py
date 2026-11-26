"""Rename catch-up -> consumption spike spread / spike hour (user request 2026-11-26: the team
does not understand "catch-up").

* model CatchUpSpread -> ConsumptionSpikeSpread (table wareApp_catchupspread ->
  wareApp_consumptionspikespread)
* ConsumptionSpikeSpread.catch_up_at -> spike_at, RecoveryMonitor.catch_up_at -> spike_at
* hours_detail entries of old spreads: kind "catch_up" -> "spike_hour" (reversible)

Rename only: no data is added or removed. Origin: Ashu
"""

from django.db import migrations

OLD, NEW = "catch_up", "spike_hour"


def _swap_kind(apps, old, new):
    """Rewrite the ``kind`` of every hours_detail entry from ``old`` to ``new``.

    Origin: Ashu
    """
    Spread = apps.get_model("wareApp", "ConsumptionSpikeSpread")
    for spread in Spread.objects.only("id", "hours_detail").iterator():
        detail = spread.hours_detail or []
        if any(h.get("kind") == old for h in detail):
            spread.hours_detail = [{**h, "kind": new} if h.get("kind") == old else h for h in detail]
            spread.save(update_fields=["hours_detail"])


def forwards(apps, schema_editor):
    """Old spreads: kind catch_up -> spike_hour.

    Origin: Ashu
    """
    _swap_kind(apps, OLD, NEW)


def backwards(apps, schema_editor):
    """Undo: kind spike_hour -> catch_up.

    Origin: Ashu
    """
    _swap_kind(apps, NEW, OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("wareApp", "0115_catch_up_spread_record"),
    ]

    operations = [
        migrations.RenameModel(old_name="CatchUpSpread", new_name="ConsumptionSpikeSpread"),
        migrations.RenameField(model_name="consumptionspikespread", old_name="catch_up_at", new_name="spike_at"),
        migrations.RenameField(model_name="recoverymonitor", old_name="catch_up_at", new_name="spike_at"),
        migrations.RunPython(forwards, backwards),
    ]
