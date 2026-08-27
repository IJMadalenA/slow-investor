"""Seed del roster de superinversores aprobado (F56.b).

Los 13 filers validados por el usuario. CIKs verificados contra EDGAR
(submissions JSON responde por cada uno). Editables después vía admin.
"""

from django.db import migrations

ROSTER = [
    ("0001067983", "Berkshire Hathaway"),
    ("0001649339", "Scion Asset Management"),
    ("0001336528", "Pershing Square Capital"),
    ("0001061768", "Baupost Group"),
    ("0001452937", "Gotham Asset Management"),
    ("0001079114", "Greenlight Capital"),
    ("0001403570", "Oaktree Capital"),
    ("0001709323", "Himalaya Capital"),
    ("0001549575", "Pabrai Investment Funds"),
    ("0001568820", "Aquamarine Capital"),
    ("0000915191", "Fairfax Financial Holdings"),
    ("0001490985", "Akre Capital Management"),
    ("0001569205", "Fundsmith LLP"),
]


def seed(apps, schema_editor):
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    for cik, name in ROSTER:
        WatchedFiler.objects.update_or_create(
            kind="superinvestor",
            cik=cik,
            defaults={"name": name, "active": True},
        )


def unseed(apps, schema_editor):
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    WatchedFiler.objects.filter(kind="superinvestor", cik__in=[c for c, _ in ROSTER]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("whales", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
