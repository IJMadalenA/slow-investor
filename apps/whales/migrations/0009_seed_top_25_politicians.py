"""Seed idempotente del Comité Top-25 (F56.e.7): metadatos institucionales.

update_or_create por name__iexact — los 8 que ya existían por seeds previos
solo reciben sus metadatos; los 17 restantes se crean. Re-correr = 0 cambios.
"""

from django.db import migrations

TOP_25 = [
    {
        "name": "Nancy Pelosi",
        "chamber": "House",
        "party": "D",
        "state": "CA",
        "notes": "Tech LEAPS, CHIPS Act, Foreign Affairs",
    },
    {
        "name": "Michael McCaul",
        "chamber": "House",
        "party": "R",
        "state": "TX",
        "notes": "Foreign Affairs, Semiconductor Caucus",
    },
    {
        "name": "Sheldon Whitehouse",
        "chamber": "Senate",
        "party": "D",
        "state": "RI",
        "notes": "Judiciary, Antitrust, Budget",
    },
    {
        "name": "Dave McCormick",
        "chamber": "Senate",
        "party": "R",
        "state": "PA",
        "notes": "Banking, Financial Services",
    },
    {
        "name": "Richard Blumenthal",
        "chamber": "Senate",
        "party": "D",
        "state": "CT",
        "notes": "Armed Services, Judiciary",
    },
    {
        "name": "Josh Gottheimer",
        "chamber": "House",
        "party": "D",
        "state": "NJ",
        "notes": "Financial Services, Banking",
    },
    {
        "name": "Tina Smith",
        "chamber": "Senate",
        "party": "D",
        "state": "MN",
        "notes": "Agriculture, Nutrition",
    },
    {
        "name": "David J. Taylor",
        "chamber": "House",
        "party": "R",
        "state": "OH",
        "notes": "High-frequency corporate swings",
    },
    {
        "name": "Dan Crenshaw",
        "chamber": "House",
        "party": "R",
        "state": "TX",
        "notes": "Energy & Commerce",
    },
    {
        "name": "Austin Scott",
        "chamber": "House",
        "party": "R",
        "state": "GA",
        "notes": "Armed Services, Defense contracts",
    },
    {
        "name": "Warren Davidson",
        "chamber": "House",
        "party": "R",
        "state": "OH",
        "notes": "Financial Services",
    },
    {
        "name": "Ashley Moody",
        "chamber": "Executive",
        "party": "R",
        "state": "FL",
        "notes": "Semiconductor & Big Tech focus",
    },
    {
        "name": "John Fetterman",
        "chamber": "Senate",
        "party": "D",
        "state": "PA",
        "notes": "Concentrated single-stock positions",
    },
    {
        "name": "Donald Norcross",
        "chamber": "House",
        "party": "D",
        "state": "NJ",
        "notes": "Armed Services",
    },
    {
        "name": "Terri Sewell",
        "chamber": "House",
        "party": "D",
        "state": "AL",
        "notes": "Ways and Means",
    },
    {
        "name": "Bryan Steil",
        "chamber": "House",
        "party": "R",
        "state": "WI",
        "notes": "Financial Services",
    },
    {
        "name": "Alex Padilla",
        "chamber": "Senate",
        "party": "D",
        "state": "CA",
        "notes": "Environment, Public Works, Judiciary",
    },
    {
        "name": "Nick LaLota",
        "chamber": "House",
        "party": "R",
        "state": "NY",
        "notes": "Armed Services, Small Business",
    },
    {
        "name": "Rick Scott",
        "chamber": "Senate",
        "party": "R",
        "state": "FL",
        "notes": "Armed Services, Large-cap allocations",
    },
    {
        "name": "Michael Guest",
        "chamber": "House",
        "party": "R",
        "state": "MS",
        "notes": "Ethics, Appropriations",
    },
    {
        "name": "Tom McClintock",
        "chamber": "House",
        "party": "R",
        "state": "CA",
        "notes": "Judiciary, Budget",
    },
    {
        "name": "Dwight Evans",
        "chamber": "House",
        "party": "D",
        "state": "PA",
        "notes": "Ways and Means",
    },
    {
        "name": "Kelly Morrison",
        "chamber": "House",
        "party": "D",
        "state": "MN",
        "notes": "Healthcare, Energy",
    },
    {
        "name": "Pete Stauber",
        "chamber": "House",
        "party": "R",
        "state": "MN",
        "notes": "Natural Resources, Mining & Energy",
    },
    {
        "name": "Cleo Fields",
        "chamber": "House",
        "party": "D",
        "state": "LA",
        "notes": "High-frequency small transactions",
    },
]


def seed_top_25(apps, schema_editor):
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    for entry in TOP_25:
        WatchedFiler.objects.update_or_create(
            kind="politician",
            name__iexact=entry["name"],
            defaults={
                "name": entry["name"],
                "active": True,
                "cik": None,
                "party": entry["party"],
                "chamber": entry["chamber"],
                "state": entry["state"],
                "notes": entry["notes"],
            },
        )


def unseed_metadata(apps, schema_editor):
    """Reversible: limpia SOLO los metadatos, nunca borra filers."""
    WatchedFiler = apps.get_model("whales", "WatchedFiler")
    names = [e["name"] for e in TOP_25]
    WatchedFiler.objects.filter(kind="politician", name__iexact__in=names).update(
        party="", chamber="", state="", notes=""
    )


class Migration(migrations.Migration):
    dependencies = [
        ("whales", "0008_watchedfiler_metadata"),
    ]

    operations = [
        migrations.RunPython(seed_top_25, unseed_metadata),
    ]
