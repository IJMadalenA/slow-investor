"""Tests de perfiles sectoriales (taxonomía GICS + fallback SIC)."""

from __future__ import annotations

import pytest

from apps.fundamentals.services import sector_profile as svc
from apps.fundamentals.services.sector_profile import SECTOR_PROFILES


def test_gics_technology_profile() -> None:
    class Fake:
        sector = "Technology"
        sic = "3571"

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["technology"]


def test_gics_financial_services_profile() -> None:
    class Fake:
        sector = "Financial Services"
        sic = "6021"

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["financial_services"]


def test_gics_healthcare_partial_match() -> None:
    class Fake:
        sector = "Healthcare"
        sic = "2834"

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["healthcare"]


def test_healthcare_rule_distinguishes_mature_pharma_from_biotech() -> None:
    # Regresión F28: PFE FP — mega-caps maduras NO están protegidas por la tolerancia R&D.
    class Fake:
        sector = "Healthcare"
        sic = "2834"

    rule = svc.cio_rule_for(Fake())  # type: ignore[arg-type]
    assert "applies ONLY to" in rule
    assert "patent cliff" in rule
    assert "capped at WEAK_SELL or SELL" in rule


def test_consumer_discretionary_maps_to_consumer() -> None:
    class Fake:
        sector = "Consumer Discretionary"
        sic = "5940"

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["consumer"]


def test_fallback_to_sic_financial_when_no_gics() -> None:
    class Fake:
        sector = ""
        sic = "6719"

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["financial_services"]


def test_unknown_sector_falls_back_to_general() -> None:
    class Fake:
        sector = "Widgets R Us"
        sic = "9999"

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["general"]


def test_empty_everything_falls_back_to_general() -> None:
    class Fake:
        sector = ""
        sic = ""

    profile = svc.profile_for(Fake())  # type: ignore[arg-type]
    assert profile == SECTOR_PROFILES["general"]


def test_sector_note_for_contains_profile_and_context() -> None:
    class Fake:
        sector = "Technology"
        sic = "3571"

    note = svc.sector_note_for(Fake())  # type: ignore[arg-type]
    assert note.startswith("PERFIL SECTORIAL: TECNOLOGÍA/SOFTWARE (Technology).")
    assert "CAGR" in note


def test_sector_note_for_financial_sic_without_gics() -> None:
    class Fake:
        sector = ""
        sic = "6021"

    note = svc.sector_note_for(Fake())  # type: ignore[arg-type]
    assert "SIC 6021 (financiero)" in note


def test_cio_rule_for_general_is_empty() -> None:
    class Fake:
        sector = "Widgets"
        sic = "9999"

    assert svc.cio_rule_for(Fake()) == ""  # type: ignore[arg-type]


def test_cio_rule_for_consumer_mentions_value_trap() -> None:
    class Fake:
        sector = "Consumer Defensive"
        sic = "5411"

    rule = svc.cio_rule_for(Fake())  # type: ignore[arg-type]
    assert "DOGMATIC RULE 1" in rule


def test_financial_cio_rule_mentions_nim_not_anomaly() -> None:
    # Regresión F25.6: NIM bruto alto (40-60%) no es data anomaly para el CIO.
    class Fake:
        sector = "Financial Services"
        sic = "6021"

    rule = svc.cio_rule_for(Fake())  # type: ignore[arg-type]
    assert "DO NOT classify high NIM percentages (e.g. 40-60%) as data anomalies" in rule
    assert "Gross Interest Income" in rule


@pytest.mark.parametrize(
    ("gics", "expected_key"),
    [
        ("Financial Services", "financial_services"),
        ("Technology", "technology"),
        ("Healthcare", "healthcare"),
        ("Industrials", "industrials"),
        ("Consumer Cyclical", "consumer"),
        ("Energy", "energy"),
        ("Basic Materials", "energy"),
        ("Communication Services", "communication_services"),
        ("Utilities", "utilities"),
        ("Real Estate", "real_estate"),
    ],
)
def test_gics_mapping_table(gics: str, expected_key: str) -> None:
    class Fake:
        sector = gics
        sic = "0000"

    assert svc.profile_for(Fake()) == SECTOR_PROFILES[expected_key]  # type: ignore[arg-type]


def test_utilities_cio_rule_tolerates_leverage() -> None:
    class Fake:
        sector = "Utilities"
        sic = "4911"

    rule = svc.cio_rule_for(Fake())  # type: ignore[arg-type]
    assert "do NOT penalize leverage" in rule


def test_real_estate_cio_rule_prefers_ffo() -> None:
    class Fake:
        sector = "Real Estate"
        sic = "6798"

    rule = svc.cio_rule_for(Fake())  # type: ignore[arg-type]
    assert "NOT net income" in rule


def test_communication_services_note_mentions_capex() -> None:
    class Fake:
        sector = "Communication Services"
        sic = "4899"

    note = svc.sector_note_for(Fake())  # type: ignore[arg-type]
    assert "capex" in note


def test_communication_rule_requires_moat_or_positive_fcf() -> None:
    # Regresión F26: la protección capex no ampara plataformas que queman caja sin foso.
    class Fake:
        sector = "Communication Services"
        sic = "4899"

    rule = svc.cio_rule_for(Fake())  # type: ignore[arg-type]
    assert "economic moat" in rule
    assert "positive Free Cash Flow" in rule
    assert "NOT protected" in rule
