"""Radar de políticos enfocados (Fase 1): campo focus + seed de los 3 activos.

Decreto del operador 2026-09-21: Pelosi, Wyden y Wasserman Schultz son el
tier de enfoque (info privilegiada + burbujas). Higgins/Rouzer quedan fuera:
retirados del Congreso — jamás generarán señales nuevas. Reversible sin
borrar filers.
"""

from django.db import migrations, models

FOCUS = [
    {
        "name": "Nancy Pelosi",
        "party": "D",
        "state": "CA",
        "chamber": "House",
        "notes": "FOCUS · Tech LEAPS, CHIPS Act, Foreign Affairs",
    },
    {
        "name": "Ron Wyden",
        "party": "D",
        "state": "OR",
        "chamber": "Senate",
        "notes": "FOCUS · Finance, Energy; opciones vía cónyuge",
    },
    {
        "name": "Debbie Wasserman Schultz",
        "party": "D",
        "state": "FL",
        "chamber": "House",
        "notes": "FOCUS · Appropriations, frequent small-cap swings",
    },
]


def seed_focus(apps, schema_editor):
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    for entry in FOCUS:
        WatchedFiler.objects.update_or_create(
            kind="politician",
            name__iexact=entry["name"],
            defaults={
                "name": entry["name"],
                "active": True,
                "cik": None,
                "party": entry["party"],
                "state": entry["state"],
                "chamber": entry["chamber"],
                "focus": True,
                "notes": entry["notes"],
            },
        )


def unseed_focus(apps, schema_editor):
    """Reversible: quita el flag y los metadatos, nunca borra filers."""
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    names = [e["name"] for e in FOCUS]
    WatchedFiler.objects.filter(kind="politician", name__iexact__in=names).update(
        focus=False, party="", state="", chamber="", notes=""
    )


class Migration(migrations.Migration):
    dependencies = [
        ("whales", "0009_seed_top_25_politicians"),
    ]

    operations = [
        migrations.AddField(
            model_name="watchedfiler",
            name="focus",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(seed_focus, unseed_focus),
    ]
