"""Tests del Admin NERV — vistas custom y generadores SVG (mapa de cobertura).

Cobertura por pieza de config/admin_views.py:
  - TestAuthAccess         — perímetro de login de las 7 URLs custom (parametrizado).
  - TestSvgGenerators      — gauge_svg / bars_svg / _verdict_columns_svg / _arc_path /
                             _price_chart_svg / _kv_pairs: unit puros, sin BD.
  - TestRadarView          — F52: empty-DB real + cableado de servicios (mock canónico).
  - TestCalendarView       — F52: empty-DB real + next_filing / posición vs watchlist.
  - TestMonitorView        — F6.B: escalera de severidad BLOCKED>CRITICAL>STALE>NOSTMT>OK,
                             ventanas acumulativas MONITOR_WINDOWS y gaps, todo BD real.
  - TestPerformanceView    — F6.A: empty-state honesto, PENDING→fecha estimada,
                             MATURED→scorecard desde BD.
  - TestSupplyChainView    — F6.C: normalización casefold, cartera, severidad por n,
                             stopphrases, kinds separados + vista.
  - TestEvaluateErrorPaths — replay inexistente, excepción inesperada, param malformado.

No se testea (decisión documentada):
  - build_weekly_report raising en dashboard → fail-fast intencional (500); el
    servicio tiene sus propios tests de edge (tests/test_weekly_report.py).
  - QA visual (glifos, LEDs, screenshots) → browser QA por fase, no pytest.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.test import Client

from config import admin_views

CUSTOM_ADMIN_URLS = [
    "/admin/dashboard/",
    "/admin/radar/",
    "/admin/calendar/",
    "/admin/evaluate/",
    "/admin/monitor/",
    "/admin/performance/",
    "/admin/supply-chain/",
]


def _company(ticker: str, **kw: Any):
    from apps.filings.models import Company

    defaults = {"name": f"{ticker} Corp", "sector": "Tech", "exchange": "NASDAQ"}
    defaults.update(kw)
    return Company.objects.create(ticker=ticker, **defaults)


def _filing(company):
    from apps.filings.models import Filing

    return Filing.objects.create(
        company=company,
        accession_number=f"0000-{company.ticker}",
        form_type="10-K",
        filing_date=date.today() - timedelta(days=30),
    )


def _price(company, days_ago: int):
    from apps.market.models import DailyPrice

    return DailyPrice.objects.create(
        company=company, trade_date=date.today() - timedelta(days=days_ago), close=10.0
    )


def _balance(company, days_ago: int):
    from apps.fundamentals.models import Statement

    return Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=date.today() - timedelta(days=days_ago),
    )


class TestAuthAccess:
    """Las 7 URLs custom requieren staff: anónimo → 302 a login."""

    @pytest.mark.django_db
    @pytest.mark.parametrize("url", CUSTOM_ADMIN_URLS)
    def test_anonymous_redirects_to_login(self, client: Client, url: str) -> None:
        response = client.get(url)
        assert response.status_code == 302
        assert "/admin/login/" in response["Location"]


class TestSvgGenerators:
    """Generadores SVG puros — contratos de geometría y casos límite."""

    def test_gauge_none_renders_empty(self) -> None:
        # None → "" (el template decide con sus flags has_*)
        assert admin_views.gauge_svg(None) == ""

    def test_gauge_vmin_equals_vmax_no_zero_division(self) -> None:
        # span clamp ≥1: vmin==vmax no divide por cero
        svg = admin_views.gauge_svg(50, vmin=50, vmax=50)
        assert 'data-value="50.0"' in svg

    def test_gauge_value_out_of_range_clamps_needle(self) -> None:
        # valor fuera de rango → aguja clamped al extremo, sin crash
        low = admin_views.gauge_svg(-10)
        high = admin_views.gauge_svg(200)
        assert 'data-value="-10.0"' in low
        assert 'data-value="200.0"' in high

    def test_gauge_breach_above_threshold_is_red(self) -> None:
        svg = admin_views.gauge_svg(60, threshold=50)
        assert "#FF0000" in svg

    def test_gauge_below_is_bad_breaches_downward(self) -> None:
        # funnel 90%: caer bajo el umbral también es rojo
        red = admin_views.gauge_svg(10, threshold=50, below_is_bad=True)
        ok = admin_views.gauge_svg(90, threshold=50, below_is_bad=True)
        assert "#FF0000" in red
        assert "#00FFFF" in ok
        assert "#FF0000" not in ok

    def test_gauge_wobble_flag(self) -> None:
        assert "data-wobble" in admin_views.gauge_svg(50, wobble=True)
        assert "data-wobble" not in admin_views.gauge_svg(50)

    def test_gauge_unknown_color_falls_back_to_cyan(self) -> None:
        svg = admin_views.gauge_svg(50, color="nope")
        assert "#00FFFF" in svg

    def test_gauge_threshold_draws_warning_arc(self) -> None:
        svg = admin_views.gauge_svg(50, threshold=30)
        assert "rgba(255,0,0,0.12)" in svg

    def test_bars_empty_renders_empty(self) -> None:
        assert admin_views.bars_svg([]) == ""

    def test_bars_all_none_zero_height(self) -> None:
        # None → 0: barras planas, nunca crash
        svg = admin_views.bars_svg([None, None])
        assert 'height="0.0"' in svg

    def test_bars_all_zero_no_zero_division(self) -> None:
        # vmax or 1.0: todo cero no divide por cero
        assert "stroke" in admin_views.bars_svg([0, 0, 0])

    def test_bars_negative_values_clamped_to_zero(self) -> None:
        # contract: negativos → altura 0 (rect SVG con height negativo es inválido)
        svg = admin_views.bars_svg([-5, 10])
        assert 'height="-' not in svg

    def test_bars_anchor_line_and_labels(self) -> None:
        svg = admin_views.bars_svg([1, 2], labels=["A", "B"], anchor=1.5)
        assert 'stroke-dasharray="4 4"' in svg
        assert ">A</text>" in svg
        assert ">B</text>" in svg

    def test_verdict_columns_empty_renders_empty(self) -> None:
        assert admin_views._verdict_columns_svg({}) == ""
        assert admin_views._verdict_columns_svg({"UNKNOWN": 3}) == ""

    def test_verdict_columns_ignores_unknown_levels_and_shows_counts(self) -> None:
        svg = admin_views._verdict_columns_svg({"BUY": 5, "NOEXISTE": 3, "SELL": 7})
        assert ">5</text>" in svg
        assert ">7</text>" in svg
        assert "NOEXISTE" not in svg

    def test_arc_path_large_flag_over_180(self) -> None:
        # sweep 220° del gauge → flag large-arc activado
        assert "0 1 1" in admin_views._arc_path(160.0, 380.0)

    def test_sparkline_guards(self) -> None:
        # <2 cierres → vacío; ancla siempre dentro de la escala; volumen None → barra 0
        assert admin_views._price_chart_svg([], None) == ""
        svg = admin_views._price_chart_svg(
            [
                {"d": date(2026, 1, 1), "c": 1.0, "v": 5.0},
                {"d": date(2026, 1, 2), "c": 2.0, "v": None},
                {"d": date(2026, 1, 3), "c": 3.0, "v": 8.0},
            ],
            1.5,
        )
        assert 'stroke-dasharray="4 4"' in svg
        assert svg.count("<rect") >= 2

    # --- señal continua (5 niveles) ---

    def test_tier_color_semantics(self) -> None:
        age_tiers: list[tuple[float, str]] = [
            (7, "muy_pos"),
            (14, "pos"),
            (30, "neu"),
            (45, "neg"),
            (60, "muy_neg"),
        ]
        c = admin_views._tier_color
        # edad: reciente verde brillante → caducado rojo brillante
        assert c(2, age_tiers) == "#39FF14"
        assert c(20, age_tiers) == "#D8D8D0"
        assert c(40, age_tiers) == "#FF9900"
        assert c(60, age_tiers) == "#FF3030"
        # fuera del último límite → nivel del último tramo
        assert c(99, age_tiers) == "#FF3030"

    def test_gauge_tiers_replace_binary_red(self) -> None:
        age_tiers: list[tuple[float, str]] = [
            (7, "muy_pos"),
            (14, "pos"),
            (30, "neu"),
            (45, "neg"),
            (60, "muy_neg"),
        ]
        svg = admin_views.gauge_svg(2, vmin=0, vmax=60, tiers=age_tiers, size=132)
        assert "#39FF14" in svg  # aguja+caja en verde brillante
        assert "#FF0000" not in svg  # sin zona roja de threshold
        # legacy intacto: sin tiers, threshold sigue pintando rojo
        legacy = admin_views.gauge_svg(5, vmin=0, vmax=10, threshold=3)
        assert "#FF0000" in legacy

    def test_diverging_bar(self) -> None:
        tiers: list[tuple[float, str]] = [
            (-30, "muy_neg"),
            (-10, "neg"),
            (10, "neu"),
            (25, "pos"),
            (150, "muy_pos"),
        ]
        assert admin_views._diverging_bar_svg(None) == ""
        neg = admin_views._diverging_bar_svg(-36, tiers=tiers)
        assert "#FF3030" in neg  # -36 → muy negativa
        assert "<polygon" not in neg  # dentro de escala → sin flecha
        # fuera de escala por arriba → flecha y verde brillante
        boom = admin_views._diverging_bar_svg(200, tiers=tiers)
        assert "<polygon" in boom
        assert "#39FF14" in boom
        # el valor exacto siempre visible con signo
        assert "+200%" in boom
        assert "-36%" in neg

    def test_kv_pairs_contract(self) -> None:
        # no-dict → []; None y anidados omitidos; floats con 4 dígitos significativos
        assert admin_views._kv_pairs("nope") == []
        pairs = admin_views._kv_pairs({"a": None, "b": {"x": 1}, "c": [1], "d": 1.5, "e": "v"})
        assert pairs == [("d", "1.5"), ("e", "v")]


class TestRadarView:
    """F52 radar — comparador de candidatos + rotación sectorial."""

    @pytest.mark.django_db
    def test_empty_db_renders_quiet(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/radar/")
        assert response.status_code == 200
        assert response.context["has_compare"] is False
        assert response.context["has_rotation"] is False

    @pytest.mark.django_db
    def test_renders_comparator_and_rotation(self, client: Client, admin_user, monkeypatch) -> None:
        # cableado de la vista: los servicios tienen tests propios en test_radar
        monkeypatch.setattr(
            admin_views,
            "sweep_compare",
            lambda days, limit: [
                {
                    "ticker": "TEST",
                    "sector": "Tech",
                    "swept_at": "2026-08-25",
                    "pe": 12.3,
                    "ev_ebitda": 8.1,
                    "fcf_yield_pct": 4.4,
                    "debt_to_equity": 0.4,
                }
            ],
        )
        monkeypatch.setattr(
            admin_views,
            "sector_rotation",
            lambda months: {"weeks": [{"week": "2026-W34", "sectors": {"Tech": 2}}]},
        )
        client.force_login(admin_user)
        response = client.get("/admin/radar/")
        assert response.status_code == 200
        assert response.context["compare_table"]["rows"][0][0] == "TEST"
        assert "Tech" in response.context["rotation_table"]["headers"]


class TestCalendarView:
    """F52 calendario — ex-dividendos proyectados y ventanas de filing."""

    @pytest.mark.django_db
    def test_empty_db_renders_quiet(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/calendar/")
        assert response.status_code == 200
        assert response.context["next_filing"] is None
        assert response.context["has_dividends"] is False

    @pytest.mark.django_db
    def test_next_filing_and_position_flag(self, client: Client, admin_user, monkeypatch) -> None:
        start = date.today() + timedelta(days=5)
        monkeypatch.setattr(
            admin_views,
            "upcoming_events",
            lambda days_ahead: {
                "dividends": [
                    {
                        "ticker": "DIV",
                        "estimated_ex_date": str(start),
                        "median_annual_gap_days": 91,
                        "last_actual_ex_date": "2026-05-01",
                        "has_position": True,
                    }
                ],
                "filings": [
                    {
                        "ticker": "DIV",
                        "form_type": "10-K",
                        "expected_window_start": str(start),
                        "expected_window_end": str(start + timedelta(days=30)),
                        "last_filing_date": None,
                    }
                ],
            },
        )
        client.force_login(admin_user)
        response = client.get("/admin/calendar/")
        assert response.status_code == 200
        next_filing = response.context["next_filing"]
        assert next_filing["days_until"] == 5
        assert next_filing["in_window"] is False
        # posición activa → "sí" destacado, no watchlist
        assert response.context["dividends_table"]["rows"][0][5] == {
            "content": "sí",
            "class": "font-semibold",
        }

    @pytest.mark.django_db
    def test_open_window_wins_hero(self, client: Client, admin_user, monkeypatch) -> None:
        """F61: una ventana ABIERTA (start <= hoy <= end) protagoniza el héroe
        sobre un filing futuro — lo accionable va primero."""
        from datetime import timedelta as td

        today = date.today()
        abierta_start, abierta_end = today - td(days=14), today + td(days=14)
        futuro_start = today + td(days=35)
        monkeypatch.setattr(
            admin_views,
            "upcoming_events",
            lambda days_ahead: {
                "dividends": [],
                "filings": [
                    {
                        "ticker": "FUT",
                        "form_type": "10-K",
                        "expected_window_start": str(futuro_start),
                        "expected_window_end": str(futuro_start + td(days=28)),
                        "last_filing_date": None,
                    },
                    {
                        "ticker": "WMT",
                        "form_type": "10-Q",
                        "expected_window_start": str(abierta_start),
                        "expected_window_end": str(abierta_end),
                        "last_filing_date": "2026-05-29",
                    },
                ],
            },
        )
        client.force_login(admin_user)
        response = client.get("/admin/calendar/")
        next_filing = response.context["next_filing"]
        assert next_filing["ticker"] == "WMT"
        assert next_filing["in_window"] is True
        assert next_filing["days_until"] == 0
        assert response.context["filing_state"] == "bad"
        # la fila abierta se marca
        assert response.context["filings_table"]["rows"][0][0] == "ABIERTA"

    @pytest.mark.django_db
    def test_filings_flag_active_position(self, client: Client, admin_user, monkeypatch) -> None:
        """F61: los filings marcan posición activa (riesgo de refresh)."""
        from apps.filings.models import Company
        from apps.portfolio.models import Position

        company = Company.objects.create(ticker="POSC")
        Position.objects.create(
            company=company,
            average_buy_price="100",
            shares="10",
            entry_date="2026-01-15",
        )
        start = date.today() + timedelta(days=3)
        monkeypatch.setattr(
            admin_views,
            "upcoming_events",
            lambda days_ahead: {
                "dividends": [],
                "filings": [
                    {
                        "ticker": "POSC",
                        "form_type": "10-Q",
                        "expected_window_start": str(start),
                        "expected_window_end": str(start + timedelta(days=28)),
                        "last_filing_date": None,
                    }
                ],
            },
        )
        client.force_login(admin_user)
        response = client.get("/admin/calendar/")
        filings_table = response.context["filings_table"]
        assert filings_table["rows"][0][1]["class"] == "font-semibold"
        assert response.context["has_active"] is True


class TestMonitorView:
    """F6.B monitor — escalera de severidad BLOCKED>CRITICAL>STALE>NOSTMT>OK."""

    @pytest.mark.django_db
    def test_empty_db_kpis_zero(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/monitor/")
        assert response.status_code == 200
        kpis = response.context["kpis"]
        assert kpis["total"] == 0
        assert kpis["ok"] == 0
        assert response.context["ingestion_week"]["filings"] == 0

    @pytest.mark.django_db
    def test_severity_ladder_complete(self, client: Client, admin_user) -> None:
        # una empresa por estado: la escalera BLOCKED>CRITICAL>STALE>NOSTMT>OK exacta
        from apps.filings.models import IngestionBlock
        from apps.nlp.models import CompanySentiment

        ok = _company("MOK")
        _price(ok, days_ago=1)
        _balance(ok, days_ago=10)
        CompanySentiment.objects.create(company=ok)

        nostmt = _company("MNS")
        _price(nostmt, days_ago=1)
        CompanySentiment.objects.create(company=nostmt)

        stale = _company("MST")
        _price(stale, days_ago=100)  # > trimestre (92) pero ≤ año (365)
        _balance(stale, days_ago=10)
        CompanySentiment.objects.create(company=stale)

        critical = _company("MCR")  # sin precios
        _balance(critical, days_ago=10)
        CompanySentiment.objects.create(company=critical)

        blocked = _company("MBL")
        _price(blocked, days_ago=1)
        _balance(blocked, days_ago=10)
        CompanySentiment.objects.create(company=blocked)
        IngestionBlock.objects.create(ticker="MBL", reason="SEC_VACIO")

        client.force_login(admin_user)
        response = client.get("/admin/monitor/")
        assert response.status_code == 200
        kpis = response.context["kpis"]
        assert kpis == {
            "total": 5,
            "ok": 1,
            "stale": 1,
            "nostmt": 1,
            "critical": 1,
            "blocked": 1,
        }
        alerts = response.context["alerts"]
        assert alerts[0]["state"] == "BLOCKED"  # orden por severidad
        states_in_table = {row["ticker"] for row in response.context["table_rows"]}
        assert "MOK" not in states_in_table  # OK excluido de la tabla de alertas
        assert {"MNS", "MST", "MCR", "MBL"} <= states_in_table

    @pytest.mark.django_db
    def test_windows_are_cumulative(self, client: Client, admin_user) -> None:
        # precio de ayer cuenta en las 5 ventanas; 120d solo en semestre/año
        from apps.nlp.models import CompanySentiment

        fresh = _company("WFRESH")
        _price(fresh, days_ago=1)
        CompanySentiment.objects.create(company=fresh)
        old = _company("WOLD")
        _price(old, days_ago=120)
        CompanySentiment.objects.create(company=old)

        client.force_login(admin_user)
        response = client.get("/admin/monitor/")
        windows = {w["label"]: w for w in response.context["windows"]}
        assert windows["semana"]["prices"] == 1
        assert windows["trimestre"]["prices"] == 1  # 120d > 92
        assert windows["año"]["prices"] == 2

    @pytest.mark.django_db
    def test_gaps_counters(self, client: Client, admin_user) -> None:
        from apps.nlp.models import CompanySentiment

        full = _company("GFULL")
        _price(full, days_ago=1)
        _balance(full, days_ago=5)
        CompanySentiment.objects.create(company=full)

        _company("GBARE")  # sin nada: no_prices + no_balance + no_sentiment

        client.force_login(admin_user)
        response = client.get("/admin/monitor/")
        assert response.context["gaps"] == {
            "no_prices": 1,
            "no_balance": 1,
            "no_sentiment": 1,
        }

    def test_alert_table_renders_with_universe_priority(self, client: Client, admin_user) -> None:
        """v2: table_shown/hidden_count reales (antes: panel vacío), telemetría
        de corridas en contexto y alertas del universo primero."""
        stale = _company("MALRT", sic="0000")
        _price(stale, days_ago=400)  # CRITICAL (fuera del año)

        client.force_login(admin_user)
        response = client.get("/admin/monitor/")
        assert response.status_code == 200
        # M1: la tabla de alertas ya no está vacía
        assert response.context["table_shown"]
        assert response.context["hidden_count"] == 0
        shown = response.context["table_shown"]
        assert shown[0]["ticker"] == "MALRT"
        # M3/M4: universo + telemetría cableados
        assert "UNIVERSO ACTIVO" in response.content.decode()
        assert "CORRIDAS DE INGESTA" in response.content.decode()
        assert response.context["telemetry"]["last_7d"]["runs"] == 0
        # 0 corridas en 24h → LED warn (no bad, sin fallos)
        assert response.context["runs_state"] == "warn"


class TestPerformanceView:
    """F6.A rendimiento del Tribunal — maduración y scorecard desde BD."""

    def _verdict(self, ticker: str, verdict: str = "BUY", source: str = "hunt"):
        from apps.supply_chain.models import TribunalVerdict

        return TribunalVerdict.objects.create(
            company=_company(ticker), source=source, verdict=verdict, rationale="test"
        )

    @pytest.mark.django_db
    def test_empty_db_shows_honest_banner(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/performance/")
        assert response.status_code == 200
        assert response.context["empty"] is True
        assert "SIN OUTCOMES MADURADOS" in response.content.decode()

    @pytest.mark.django_db
    def test_thesis_causal_panel(self, client: Client, admin_user) -> None:
        """F57 en superficie: estados de tesis, transición reciente y propuesta 💡."""
        from apps.core.models import SystemEvent
        from apps.supply_chain.models import ThesisTransition, VerdictOutcome

        verdict = self._verdict("TESIS")
        outcome = VerdictOutcome.objects.create(verdict=verdict)
        ThesisTransition.objects.create(
            outcome=outcome,
            from_state="VIGENTE",
            to_state="INVALIDADA",
            reason="corrupción de premisas: margen -4.2pp",
            evidence={"violations": ["margen"]},
        )
        SystemEvent.objects.create(
            company=verdict.company,
            kind=SystemEvent.Kind.PROPOSAL,
            message="Doblar posición en TESIS: VENCIDA + upside +30.0%",
            payload={"upside_pct": 30.0},
        )

        client.force_login(admin_user)
        response = client.get("/admin/performance/")
        assert response.status_code == 200
        content = response.content.decode()
        assert "TESIS — BACKTEST CAUSAL" in content
        assert response.context["thesis_counts"] == {"VIGENTE": 1}
        assert response.context["proposal_n"] == 1
        assert "corrupción de premisas: margen -4.2pp" in content
        assert "Doblar posición en TESIS" in content
        # typo muerto + horizonte dinámico
        assert "HORIENTE" not in content
        assert "HORIZONTE 6M" in content
        # INMEDIBLES dim cuando 0
        assert "INMEDIBLES" in content

    @pytest.mark.django_db
    def test_pending_outcome_lists_estimated_due(self, client: Client, admin_user) -> None:
        # PENDING → fila en PRÓXIMAS MADURACIONES con due = created_at + 6 meses
        from apps.supply_chain.models import VerdictOutcome
        from apps.supply_chain.services.outcomes import (
            DEFAULT_HORIZON_MONTHS,
            add_months,
        )

        verdict = self._verdict("PENDT")
        outcome = VerdictOutcome.objects.create(verdict=verdict)
        assert outcome.status == VerdictOutcome.Status.PENDING

        client.force_login(admin_user)
        response = client.get("/admin/performance/")
        assert response.status_code == 200
        assert response.context["pending_n"] == 1
        assert response.context["matured_n"] == 0
        row = response.context["pend_rows"][0]
        assert row["ticker"] == "PENDT"
        expected_due = add_months(verdict.created_at.date(), DEFAULT_HORIZON_MONTHS)
        assert row["due"] == expected_due.isoformat()
        assert "PRÓXIMAS MADURACIONES" in response.content.decode()

    @pytest.mark.django_db
    def test_matured_outcome_feeds_scorecard(self, client: Client, admin_user) -> None:
        # MATURED con alpha>0 en nivel BUY → hit real calculado desde BD
        from apps.supply_chain.models import VerdictOutcome

        verdict = self._verdict("MATT", verdict="BUY", source="hunt")
        VerdictOutcome.objects.create(
            verdict=verdict,
            status=VerdictOutcome.Status.MATURED,
            base_date=date.today() - timedelta(days=200),
            final_date=date.today(),
            base_price=10.0,
            final_price=11.0,
            ticker_return_pct=10.0,
            market_return_pct=2.0,
            alpha_pct=8.0,
        )

        client.force_login(admin_user)
        response = client.get("/admin/performance/")
        assert response.status_code == 200
        assert response.context["empty"] is False
        assert response.context["matured_n"] == 1
        oracle = response.context["oracle_sources"]
        assert oracle[0]["name"] == "hunt"
        assert oracle[0]["hit_rate"] == 100
        assert oracle[0]["led"] == "green"


class TestSupplyChainView:
    """F6.C supply chain — agregación de contrapartes compartidas."""

    def _mention(self, ticker: str, name: str, model_name: str = "supplier"):
        from apps.filings.models import Company, Filing
        from apps.supply_chain.models import CustomerMention, Extraction, SupplierMention

        company, _ = Company.objects.get_or_create(
            ticker=ticker,
            defaults={"name": f"{ticker} Corp", "sector": "Tech", "exchange": "NASDAQ"},
        )
        filing, _ = Filing.objects.get_or_create(
            company=company,
            accession_number=f"0000-{company.ticker}",
            defaults={"form_type": "10-K", "filing_date": date.today()},
        )
        extraction = Extraction.objects.create(company=company, filing=filing, model="test-llm")
        model = SupplierMention if model_name == "supplier" else CustomerMention
        kwargs: dict[str, Any] = {"material_or_service": "x"} if model_name == "supplier" else {}
        return model.objects.create(extraction=extraction, name=name, confidence=0.9, **kwargs)

    @pytest.mark.django_db
    def test_casefold_normalization_merges(self, db) -> None:
        # caja y espacios se normalizan → 1 fila con display de la primera mención
        self._mention("AA", "Micron Technology, Inc.")
        self._mention("BB", "MICRON TECHNOLOGY, INC.")
        self._mention("CC", "  Micron Technology, Inc. ")
        rows = admin_views._shared_counterparties("supplier")
        assert len(rows) == 1
        assert rows[0]["display"] == "Micron Technology, Inc."
        assert rows[0]["n"] == 3

    @pytest.mark.django_db
    def test_casefold_ceiling_text_differs_stays_separate(self, db) -> None:
        # ponytail ceiling documentado: texto distinto (", Inc." vs sin) NO se
        # fusiona — solo caja/espacios. Alias map si aparecen duplicados reales.
        self._mention("AA", "Micron Technology, Inc.")
        self._mention("BB", "micron technology")
        rows = admin_views._shared_counterparties("supplier")
        assert len(rows) == 2

    @pytest.mark.django_db
    def test_only_active_positions_count(self, db) -> None:
        from apps.filings.models import Company
        from apps.portfolio.models import Position

        self._mention("AA", "Supplier X")
        self._mention("BB", "Supplier X")
        for ticker, status in (("AA", Position.Status.ACTIVE), ("BB", Position.Status.CLOSED)):
            Position.objects.create(
                company=Company.objects.get(ticker=ticker),
                average_buy_price=Decimal("10"),
                shares=Decimal("1"),
                entry_date=date.today(),
                status=status,
            )
        rows = admin_views._shared_counterparties("supplier")
        assert rows[0]["in_cartera"] == 1  # CLOSED no cuenta

    @pytest.mark.django_db
    def test_severity_by_dependent_count(self, db) -> None:
        # HIGH ≥3 dependientes · MED 2 · LOW 1
        self._mention("S1", "Sup One")
        self._mention("M1", "Sup Two")
        self._mention("M2", "Sup Two")
        self._mention("H1", "Sup Three")
        self._mention("H2", "Sup Three")
        self._mention("H3", "Sup Three")
        rows = {r["display"]: r["severity"] for r in admin_views._shared_counterparties("supplier")}
        assert rows["Sup One"] == "low"
        assert rows["Sup Two"] == "medium"
        assert rows["Sup Three"] == "high"

    @pytest.mark.django_db
    def test_stopphrases_excluded(self, db) -> None:
        # nombres genéricos del filing (sin entidad real) no ensucian la tabla
        self._mention("AA", "unnamed custom component suppliers")
        self._mention("AA", "multiple sources (general)")
        self._mention("BB", "Real Supplier")
        rows = admin_views._shared_counterparties("supplier")
        assert [r["display"] for r in rows] == ["Real Supplier"]

    @pytest.mark.django_db
    def test_kinds_never_merge(self, db) -> None:
        # el mismo nombre como proveedor y como cliente son filas separadas
        self._mention("AA", "Shared Entity", model_name="supplier")
        self._mention("BB", "Shared Entity", model_name="customer")
        suppliers = admin_views._shared_counterparties("supplier")
        customers = admin_views._shared_counterparties("customer")
        assert len(suppliers) == 1
        assert len(customers) == 1

    @pytest.mark.django_db
    def test_view_empty_db(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/supply-chain/")
        assert response.status_code == 200
        assert response.context["rows"] == []
        assert response.context["n_systemic"] == 0

    @pytest.mark.django_db
    def test_view_kind_badges(self, client: Client, admin_user) -> None:
        self._mention("SA", "Prov Compartido", model_name="supplier")
        self._mention("CB", "Cliente Solo", model_name="customer")
        client.force_login(admin_user)
        response = client.get("/admin/supply-chain/")
        assert response.status_code == 200
        content = response.content.decode()
        assert "PROVEEDOR" in content
        assert "CLIENTE" in content
        kinds = {row["kind"] for row in response.context["rows"]}
        assert kinds == {"supplier", "customer"}

    @pytest.mark.django_db
    def test_coverage_and_risks_surface(self, client: Client, admin_user) -> None:
        """v2: cobertura honesta del universo, pendientes y riesgos high en tabla."""
        from apps.filings.models import Company, Filing
        from apps.supply_chain.models import Extraction, RiskMention

        company = Company.objects.create(ticker="RISK1", name="Risk Corp", exchange="NASDAQ")
        filing = Filing.objects.create(
            company=company,
            accession_number="0000-RISK1",
            form_type="10-K",
            filing_date=date.today(),
        )
        extraction = Extraction.objects.create(company=company, filing=filing, model="test-llm")
        RiskMention.objects.create(
            extraction=extraction,
            category="concentration",
            summary="Dependencia crítica de un único proveedor de semiconductores",
            severity="high",
        )

        client.force_login(admin_user)
        response = client.get("/admin/supply-chain/")
        assert response.status_code == 200
        # cobertura calculada contra el universo activo (RISK1 no está en él → 0)
        assert response.context["coverage_total"] >= 0
        assert response.context["analyzed_count"] == 1
        assert response.context["coverage_pct"] == 0  # analyzed fuera del universo
        # panel de riesgos: el high entra al top con ticker y resumen
        assert any(r["ticker"] == "RISK1" for r in response.context["top_risks"])
        content = response.content.decode()
        assert "RIESGOS EXTRAÍDOS — SEVERIDAD HIGH" in content
        assert "Dependencia crítica de un único proveedor" in content
        assert "SISTÉMICAS ≥2" in content  # botón de filtro
        # subtítulo honesto: analizados vs catálogo
        assert "empresas analizadas" in content
        assert "1 empresas analizadas" in content or "1 empresas" in content


class TestEvaluateErrorPaths:
    """Evaluate — caminos de error sin 500."""

    @pytest.mark.django_db
    def test_replay_unknown_pk_shows_error_line(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/evaluate/?verdict=deadbeef")
        assert response.status_code == 200
        assert "EJECUCIÓN NO ENCONTRADA EN MEMORIA" in response.content.decode()

    @pytest.mark.django_db
    def test_malformed_replay_param_no_crash(self, client: Client, admin_user) -> None:
        client.force_login(admin_user)
        response = client.get("/admin/evaluate/?verdict=<script>")
        assert response.status_code == 200
        # el pk malformado nunca se renderiza (error_line es mensaje fijo):
        # no hay superficie de inyección y la página degrada al error
        assert "EJECUCIÓN NO ENCONTRADA EN MEMORIA" in response.content.decode()

    @pytest.mark.django_db
    def test_unexpected_exception_degrades_to_error_line(
        self, client: Client, admin_user, monkeypatch, caplog
    ) -> None:
        # fallo no dominado → FALLO INESPERADO + log ERROR, nunca 500
        def boom(ticker: str) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(admin_views, "evaluate_now", boom)
        client.force_login(admin_user)
        with caplog.at_level("ERROR", logger="config.admin_views"):
            response = client.post("/admin/evaluate/", {"ticker": "AAPL"})
        assert response.status_code == 200
        assert "FALLO INESPERADO DEL SISTEMA" in response.content.decode()
        assert any("evaluate view falló" in r.message for r in caplog.records)
