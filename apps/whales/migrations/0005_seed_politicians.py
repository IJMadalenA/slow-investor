"""Seed del roster político aprobado (F56.c).

7 legisladores clave del STOCK Act. cik=NULL (los políticos no filan en
EDGAR); external_id se rellenará en la primera ingesta si Capitol Trades
expone su politicianId y coincide el nombre normalizado.
"""

from django.db import migrations

ROSTER = [
    "Nancy Pelosi",
    "Dan Crenshaw",
    "Tommy Tuberville",
    "Ro Khanna",
    "Michael McCaul",
    "Josh Gottheimer",
    "Mark Green",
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
        ("whales", "0004_watchedfiler_external_id_alter_watchedfiler_cik_and_more"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
