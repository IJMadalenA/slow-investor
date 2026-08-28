"""Ampliación del roster político (F56.d): los 8 legisladores del consenso.

cik=NULL (no filan en EDGAR); external_id se auto-asigna al primer match
por nombre normalizado durante la ingesta.
"""

from django.db import migrations

ROSTER = [
    "Richard Blumenthal",
    "Pat Fallon",
    "Zoe Lofgren",
    "Sheldon Whitehouse",
    "John Hickenlooper",
    "Kevin Hern",
    "Kathy Manning",
    "Dan Meuser",
]


def seed(apps, schema_editor):
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    for name in ROSTER:
        WatchedFiler.objects.get_or_create(
            kind="politician",
            name=name,
            defaults={"active": True, "cik": None},
        )


def unseed(apps, schema_editor):
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    WatchedFiler.objects.filter(kind="politician", name__in=ROSTER).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("whales", "0006_alter_watchedfiler_cik"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
