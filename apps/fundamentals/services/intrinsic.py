"""Epistemología del valor intrínseco (Fase 59, asignación Fase Z).

El valor de un negocio deriva de su capacidad de generar flujos de efectivo
(CFO - CapEx), no de la opinión del mercado sobre sus comparables. La asignación
es ONTOLÓGICA (Fase Z): el negocio ligero/moderno recibe su DCF como ancla
principal absoluta; el negocio pesado (banca, seguros, REITs, inmobiliarias)
retiene el mixto min(DCF, Graham) porque su libro tangible es la métrica
predominante. Graham en el ligero queda como dato secundario.

La extracción proyecta los facts XBRL ya ingeridos (cero red cuando el corpus
existe) y JAMÁS usa total_liabilities para la deuda neta: el pasivo operativo
no tiene coste de capital (F59, corrección estricta del operador).
"""

from __future__ import annotations

import logging
from decimal import ROUND_DOWN, Decimal
from typing import Any

from apps.core.services.singleflight import SINGLE_FLIGHT_ANCHORS, single_flight
from apps.filings.services.dei_shares import dei_shares_outstanding
from apps.filings.services.profile import fetch_sic_from_edgar
from apps.fundamentals.models import ValuationFact
from apps.fundamentals.services.scoring import is_financial_sic
from apps.fundamentals.services.statements import ingest_statements
from apps.market.services.prices import latest_price

logger = logging.getLogger(__name__)

# Parámetros firmados por el operador (Fase 59 + Reapertura Táctica 2026-09).
# ponytail: doctrina fija; si algún día dependen del perfil de riesgo,
# moverlos a settings.
# Reapertura Táctica (decreto 2026-09-07): el DCF lineal a 3% provocó la
# inanición del capital (107 órdenes de reposo a 70-500% del mercado). Dos
# fases: 5 años explícitos al ROIC proxy clamped [4.5%, 10%] + terminal
# Gordon 2.5%. La tasa de descuento distingue el foso: 8.5% para gran
# capitalización (≥$10B: la supervivencia a esa escala ya es un moat
# demostrado), 10% para el resto.
DCF_GROWTH = Decimal("0.045")  # crecimiento base de la fase explícita (prudencia)
GROWTH_FLOOR = Decimal("0.045")  # resto del mercado (4-5% del decreto)
GROWTH_CEIL = Decimal("0.10")  # tech/calidad (7-10% del decreto, cap del clamp)
NDEEP_MIN_YEARS = 3
DCF_DISCOUNT = Decimal("0.10")  # tasa exigida sin foso
DISCOUNT_MOAT = Decimal("0.085")  # tasa exigida con foso (gran capitalización)
MOAT_MCAP_USD = Decimal("10000000000")  # $10B: umbral del foso
DCF_TERMINAL_GROWTH = Decimal("0.025")  # Gordon terminal (< r)
DCF_YEARS_EXPLICIT = 5  # fase explícita del ROIC proxy; el perpetuo arranca ahí

# Fase C (C-2, doctrina de obsolescencia epistemológica): una ancla con
# period_end de más de 540 días (18 meses) es arqueología financiera, no
# verdad del negocio actual. Se trata como AUSENTE: fair_value None y el
# motor táctico aborta. Una empresa sin estados frescos no merece silla.
ANCHOR_MAX_AGE_DAYS = 540

_GRAHAM_FACTOR = Decimal("22.5")
_CENT = Decimal("0.0001")  # granularidad del ancla (4dp, ROUND_DOWN)

# Deuda FINANCIERA exclusivamente (F59): LP + CP + arrendamientos capitalizados.
# total_liabilities está PROHIBIDO: el pasivo operativo es virtuoso, no deuda.
DEBT_KEYS = (
    "long_term_debt",
    "current_portion_of_long_term_debt",
    "capital_lease_obligations",
    "finance_lease_liability_current",
    "finance_lease_liability_noncurrent",
)


def _dec(value: Any) -> Decimal | None:
    """Coerción estricta a Decimal (Fase C, C-3): strings numéricos del
    proveedor ya no degradan el fact a NULL; basura ("n/a", bool, None) → None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except ArithmeticError:
            return None
    return None


def _floor4(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_DOWN)


def dcf_value(
    fcf: Decimal | None,
    net_debt: Decimal | None,
    shares: Decimal | None,
    *,
    growth: Decimal = DCF_GROWTH,
    discount: Decimal = DCF_DISCOUNT,
    terminal_growth: Decimal = DCF_TERMINAL_GROWTH,
) -> Decimal | None:
    """DCF de dos fases por acción (Reapertura Táctica 2026-09).

    Fase explícita: FCF proyectado `DCF_YEARS_EXPLICIT` años al crecimiento
    (ROIC proxy clamped), descontado a la tasa exigida. Terminal Gordon desde
    el año 5: FCF_5 x (1+tg) / (r - tg), descontado. Equity = EV - deuda
    neta. None si el FCF no es positivo, no hay acciones o el equity
    resultante no es positivo: un DCF negativo no es un precio, es la
    ausencia de negocio.
    """
    if fcf is None or net_debt is None or shares is None:
        return None
    if fcf <= 0 or shares <= 0:
        return None
    if discount <= terminal_growth:
        return None  # C-4: curva degenerada (tg >= r) → terminal sin denominador
    pv_sum = Decimal(0)
    for year in range(1, DCF_YEARS_EXPLICIT + 1):
        flow = fcf * (1 + growth) ** year
        pv_sum += flow / (1 + discount) ** year
    terminal = (
        fcf
        * (1 + growth) ** DCF_YEARS_EXPLICIT
        * (1 + terminal_growth)
        / (discount - terminal_growth)
    )
    pv_terminal = terminal / (1 + discount) ** DCF_YEARS_EXPLICIT
    equity = pv_sum + pv_terminal - net_debt
    if equity <= 0:
        return None
    return _floor4(equity / shares)


def graham_value(eps: Decimal | None, bvps: Decimal | None) -> Decimal | None:
    """Número de Graham: sqrt(22.5 x EPS x BVPS). Solo con EPS y BVPS positivos."""
    if eps is None or bvps is None or eps <= 0 or bvps <= 0:
        return None
    return _floor4((eps * bvps * _GRAHAM_FACTOR).sqrt())


def _is_heavy_sic(sic: str) -> bool:
    """Fase Z: negocio pesado — el libro tangible es la métrica predominante.

    Bancos/seguros/holdings (is_financial_sic: 6000-6499 y 6700-6799) más
    inmobiliarias/REITs (SIC 6500-6599): su activo es el balance, no los
    flujos. SIC vacío o no numérico → no pesada (el default es ligera).
    """
    value = str(sic or "").strip()
    if not value.isdigit():
        return False
    code = int(value)
    return is_financial_sic(value) or 6500 <= code <= 6599


def fcf_growth_rate(company: Any) -> tuple[Decimal | None, str]:
    """CAGR del FCF histórico (Fase N-Deep) sobre la serie FY ya normalizada.

    Requiere >= 3 FY con FCF positivo en ambos extremos y span temporal real.
    Clamp [0%, 50%]: el CAGR negativo no castiga más allá de la prudencia
    (0%) y el techo evita proyectar fantasía a 10 años. Devuelve
    (growth o None, nota de auditoría) — None => el DCF usa el crecimiento
    base (4.5%) y la nota explica el porqué, jamás silenciosa.
    """
    from apps.fundamentals.models import Statement

    rows = Statement.objects.filter(
        company=company, statement_type="cash", fiscal_period="FY"
    ).order_by("period_end")
    series: list[tuple[Any, Decimal]] = []
    for row in rows:
        data = row.data or {}
        ocf = _dec(data.get("net_cash_from_operating_activities"))
        capex = _dec(data.get("purchase_of_plant_property_and_equipment"))
        if ocf is not None and capex is not None:
            series.append((row.period_end, ocf - abs(capex)))
    if len(series) < NDEEP_MIN_YEARS:
        return None, (
            f"serie FCF insuficiente ({len(series)} FY < {NDEEP_MIN_YEARS})"
            " -> crecimiento base 4.5%"
        )
    start, end = series[0], series[-1]
    if start[1] <= 0 or end[1] <= 0:
        return None, "FCF base o final no positivo -> crecimiento base 4.5%"
    years = (end[0] - start[0]).days / 365.25
    if years <= 0:
        return None, "span temporal inválido -> crecimiento base 4.5%"
    raw = (float(end[1]) / float(start[1])) ** (1.0 / years) - 1.0
    clamped = min(max(raw, float(GROWTH_FLOOR)), float(GROWTH_CEIL))
    note = (
        f"CAGR FCF {len(series) - 1}Y = {raw * 100:.1f}% "
        f"(serie normalizada N-Deep, clamp [4.5%, 10%] -> {clamped * 100:.1f}%)"
    )
    return Decimal(str(round(clamped, 4))).quantize(Decimal("0.0001")), note


def roic_proxy(facts: dict[str, Any]) -> Decimal | None:
    """Rentabilidad sobre capital invertido, aproximada desde facts congelados.

    FCF / (deuda neta + book tangible): lo que el negocio devuelve sobre el
    capital que sostiene su actividad. Requiere denominador positivo y book
    tangible presente (sin él el capital invertido es incognoscible).
    """
    fcf = _dec(facts.get("fcf"))
    net_debt = _dec(facts.get("net_debt"))
    tbv = _dec(facts.get("tangible_book_value"))
    if fcf is None or fcf <= 0 or tbv is None or tbv <= 0 or net_debt is None:
        return None
    capital = net_debt + tbv
    if capital <= 0:
        return None
    return fcf / capital


def _phase_one_growth(facts: dict[str, Any], cagr: Decimal | None) -> tuple[Decimal, str]:
    """Crecimiento explícito (5 años) del DCF (Reapertura Táctica 2026-09).

    Prioridad del decreto: ROIC proxy clamped [4.5%, 10%] — creces a tu
    rentabilidad sobre el capital reinvertido. Sin book tangible ni capital
    positivo → el CAGR FCF histórico (N-Deep) clamped a la misma ventana.
    Sin ninguna señal → 4.5% (prudencia). La fuente queda en la nota.
    """
    proxy = roic_proxy(facts)
    if proxy is not None:
        pct = proxy * 100
        g1 = _floor4(min(max(proxy, GROWTH_FLOOR), GROWTH_CEIL))
        note = (
            f"DCF 2 fases: g1={g1 * 100:.1f}% x{DCF_YEARS_EXPLICIT}y "
            f"(ROIC proxy {pct:.1f}% clamp [4.5%, 10%])"
        )
        return g1, note
    if cagr is not None:
        g1 = min(max(cagr, GROWTH_FLOOR), GROWTH_CEIL)
        note = (
            f"DCF 2 fases: g1={g1 * 100:.1f}% x{DCF_YEARS_EXPLICIT}y "
            f"(CAGR FCF {cagr * 100:.1f}% clamp [4.5%, 10%], sin ROIC computable)"
        )
        return g1, note
    return DCF_GROWTH, (
        f"DCF 2 fases: g1={DCF_GROWTH * 100:.1f}% x{DCF_YEARS_EXPLICIT}y "
        "(sin ROIC ni CAGR computables)"
    )


def _discount_rate(facts: dict[str, Any], price: Decimal | None) -> tuple[Decimal, str]:
    """Tasa exigida con foso (Reapertura Táctica 2026-09).

    market_cap = precio x shares congelados ≥ $10B → 8.5%: una empresa que
    sobrevive a esa escala demostró su foso. El resto paga el 10% estricto.
    """
    shares = _dec(facts.get("shares_outstanding_diluted"))
    if price is not None and shares is not None and shares > 0 and price > 0:
        mcap = price * shares
        if mcap >= MOAT_MCAP_USD:
            return (
                DISCOUNT_MOAT,
                f"r={DISCOUNT_MOAT * 100}% (mcap ${float(mcap) / 1e9:.1f}B ≥ $10B)",
            )
        return DCF_DISCOUNT, f"r={DCF_DISCOUNT * 100}% (mcap ${float(mcap) / 1e9:.1f}B < $10B)"
    return DCF_DISCOUNT, f"r={DCF_DISCOUNT * 100}% (mcap incognoscible: sin precio o shares)"


def calculate_intrinsic_value(
    facts: dict[str, Any], sic: str = "", growth: Decimal | None = None, price: float | None = None
) -> dict[str, Any]:
    """Asignación ontológica del ancla (Fase Z) con DCF de dos fases.

    Ligera/moderna (tech, farma, servicios, consumo): fair_value = DCF —
    un modelo de 1934 no gobierna un negocio de 2026; Graham queda como
    dato estadístico secundario. Pesada (banca, seguros, REITs,
    inmobiliarias): mixto min(dcf, graham) — el libro tangible domina.

    Reapertura Táctica (decreto 2026-09-07): fase explícita de 5 años al
    ROIC proxy clamped [4.5%, 10%], terminal 2.5%, y tasa de descuento
    dinámica (8.5% gran capitalización con foso demostrado, 10% resto).
    growth: CAGR del FCF histórico (fallback si el ROIC no es computable).
    price: cierre actual para el tier de market cap del descuento.

    Devuelve {dcf_value, graham_value, fair_value, model_used, growth_used,
    warnings}. fair_value None solo si NINGÚN modelo es computable: sin
    ancla no hay operación (doctrina F58, abuela de esta fase).
    """
    warnings: list[str] = []
    growth_used, growth_note = _phase_one_growth(facts, growth)
    price_dec = _dec(price)
    discount, discount_note = _discount_rate(facts, price_dec)
    warnings.append(growth_note)
    warnings.append(discount_note)
    warnings.append(f"terminal {DCF_TERMINAL_GROWTH * 100}%")
    dcf = dcf_value(
        facts.get("fcf"),
        facts.get("net_debt"),
        facts.get("shares_outstanding_diluted"),
        growth=growth_used,
        discount=discount,
    )
    if dcf is None:
        warnings.append("DCF inválido: FCF no positivo o equity negativo tras deuda neta")
    bvps = None
    shares = facts.get("shares_outstanding_diluted")
    tbv = facts.get("tangible_book_value")
    if shares is not None and shares > 0 and tbv is not None:
        bvps = tbv / shares
    graham = graham_value(facts.get("eps_diluted"), bvps)
    if graham is None:
        warnings.append("Graham inválido: EPS o book tangible no positivos")

    candidates = [(dcf, "dcf"), (graham, "graham")]
    valid = [(value, name) for value, name in candidates if value is not None]
    if not valid:
        return {
            "dcf_value": None,
            "graham_value": None,
            "fair_value": None,
            "model_used": "",
            "growth_used": growth_used,
            "warnings": warnings,
        }
    if _is_heavy_sic(sic):
        fair, model_used = min(valid, key=lambda pair: pair[0])
    else:
        # Fase Z: el DCF es la ancla principal absoluta del negocio ligero;
        # Graham solo si el DCF no es computable (nunca inventar ancla).
        fair, model_used = valid[0]
    return {
        "dcf_value": dcf,
        "graham_value": graham,
        "fair_value": fair,
        "model_used": model_used,
        "growth_used": growth_used,
        "warnings": warnings,
    }


def extract_facts_from_statements(
    income: dict[str, Any] | None,
    balance: dict[str, Any] | None,
    cash: dict[str, Any] | None,
) -> dict[str, Decimal | None] | None:
    """Proyección pura de facts XBRL crudos. None si falta algún statement.

    Sin ajustes corporativos: los valores son los declarados ante la SEC.
    Deuda neta = deuda financiera (LP + CP + leases) - caja; claves ausentes
    valen 0 (no deuda declarada = sin deuda, jamás aproximar con pasivo total).
    """
    if income is None or balance is None or cash is None:
        return None
    ocf = _dec(cash.get("net_cash_from_operating_activities"))
    capex_raw = _dec(cash.get("purchase_of_plant_property_and_equipment"))
    capex = abs(capex_raw) if capex_raw is not None else None
    fcf = ocf - capex if ocf is not None and capex is not None else None

    financial_debt = sum((_dec(balance.get(key)) or Decimal(0)) for key in DEBT_KEYS)
    cash_eq = _dec(balance.get("cash_and_equivalents")) or Decimal(0)
    net_debt = financial_debt - cash_eq

    equity = _dec(balance.get("total_equity"))
    goodwill = _dec(balance.get("goodwill")) or Decimal(0)
    intangibles = _dec(balance.get("intangible_assets")) or Decimal(0)
    tangible_book = equity - goodwill - intangibles if equity is not None else None

    shares = _dec(income.get("weighted_ave_diluted_shares_os")) or _dec(
        income.get("weighted_ave_basic_shares_os")
    )
    eps = _dec(income.get("diluted_eps")) or _dec(income.get("basic_eps"))
    return {
        "operating_cash_flow": ocf,
        "capex": capex,
        "fcf": fcf,
        "net_debt": net_debt,
        "shares_outstanding_diluted": shares,
        "eps_diluted": eps,
        "tangible_book_value": tangible_book,
    }


# --- capa ORM: extracción idempotente y universo vigilado --------------------


_USD_LABELS = ("USD", "US$", "$")
MISMATCH_FACTOR = 10.0  # >10x o <0.1x = escala imposible (Fase X)


def _profile_market_cap(ticker: str) -> float | None:
    """MarketCap del perfil FMP (Fase X): fallback INDIVIDUAL del guardián —
    el modo batch usa dei x precio y jamás toca FMP xN (rate limit)."""
    from apps.filings.services.profile import fetch_company_profile

    try:
        raw = float(fetch_company_profile(ticker).get("market_cap") or 0)
    except Exception:
        logger.warning("marketCap del perfil no disponible para %s", ticker)
        return None
    return raw or None


def _anchor_scale_guard(
    company: Any,
    facts: dict[str, Any],
    currency: str,
    *,
    allow_profile_reference: bool = True,
) -> str | None:
    """Fase X: nadie cobra un ancla con escala imposible. None = escala sana.

    1. DIVISA_NO_USD_SIN_CONVERSION: sin ratio ADR/FX verificado, una moneda
       local jamás produce un fair value comparable contra un precio USD
       (caso KT: FCF en KRW → fv $52K/acción). Política firmada: se inhabilita
       con motivo explícito, jamás se inventa una conversión.
    2. SHARES_CORRUPTED: statement vs dei:EntityCommonStockSharesOutstanding
       discrepando >10x o <0.1x — 'miles' sin escalar, el bug BUDA a escala.
    3. MKT_CAP_CORRUPTED: shares x precio vs market cap de referencia
       (dei x precio primario; perfil FMP fallback individual) discrepando.
    """
    if currency and currency.upper() not in _USD_LABELS:
        return "DIVISA_NO_USD_SIN_CONVERSION"
    shares = facts.get("shares_outstanding_diluted")
    if shares is None or float(shares) <= 0:
        return None
    shares = float(shares)
    dei = dei_shares_outstanding(getattr(company, "cik", None))
    if dei and dei > 0:
        ratio = shares / float(dei)
        if ratio > MISMATCH_FACTOR or ratio < 1 / MISMATCH_FACTOR:
            return f"SHARES_CORRUPTED (statement {shares:.0f} vs dei {float(dei):.0f})"

    row = latest_price(company.ticker)
    price = float(row.close) if row is not None and row.close else None
    if price and price > 0:
        implied_mcap = shares * price
        if dei and dei > 0:
            reference = float(dei) * price
        elif allow_profile_reference:
            reference = _profile_market_cap(company.ticker)
        else:
            reference = None
        if reference and reference > 0:
            mcap_ratio = implied_mcap / reference
            if mcap_ratio > MISMATCH_FACTOR or mcap_ratio < 1 / MISMATCH_FACTOR:
                return f"MKT_CAP_CORRUPTED (implícito {implied_mcap:.0f} vs ref {reference:.0f})"
        # Referencia sin red (X-bis, cuota FMP agotada): P/S físico. Una
        # empresa pública con $29K de mcap implícito y $6.4B de ingresos es
        # matemáticamente imposible — los filers que etiquetan 'miles'
        # coinciden consigo mismos (statement Y portada dei corrompidos por
        # igual) y solo se delatan contra su propio revenue.
        from apps.market.services.valuation import latest_statement_data

        revenue = (latest_statement_data(company.id, "income") or {}).get("total_revenue")
        if revenue and float(revenue) > 0:
            ps = implied_mcap / float(revenue)
            if ps < 0.05 or ps > 200:
                return (
                    f"MKT_CAP_CORRUPTED (P/S imposible {ps:.7f}, mcap implícito {implied_mcap:.0f})"
                )
    return None


def _purge_anchor(fact: ValuationFact, reason: str) -> None:
    """Purga Fase X: derivación a NULL con motivo — los facts congelados se
    conservan (doctrina F59: la historia no se reescribe, se inhabilita)."""
    fact.dcf_value = None
    fact.graham_value = None
    fact.fair_value = None
    fact.model_used = "DATA_CORRUPTED"
    fact.warnings = [*list(fact.warnings or []), reason]
    fact.save(
        update_fields=[
            "dcf_value",
            "graham_value",
            "fair_value",
            "model_used",
            "warnings",
            "updated_at",
        ]
    )


def sanitize_valuation_facts(*, allow_profile_reference: bool = False) -> dict[str, Any]:
    """Re-auditoría del corpus (Fase X): purga anclas con escala/divisa
    imposible de TODAS las filas con fair_value computado.

    Fase A sin red (divisa ≠ USD); Fase B con dei (shares y mcap). Un solo
    SystemEvent de resumen (1.6k eventos individuales sería spam auditable).
    """
    from apps.core.models import SystemEvent
    from apps.core.services.json import to_json_safe

    stats: dict[str, Any] = {"checked": 0, "currency_purged": 0, "scale_purged": 0, "sane": 0}
    purged_tickers: list[str] = []
    facts_to_check: list[ValuationFact] = []
    for fact in ValuationFact.objects.filter(fair_value__isnull=False).select_related("company"):
        stats["checked"] += 1
        currency = (fact.currency or "").upper()
        if currency and currency not in _USD_LABELS:
            _purge_anchor(fact, "DIVISA_NO_USD_SIN_CONVERSION")
            stats["currency_purged"] += 1
            purged_tickers.append(fact.company.ticker)
            continue
        facts_to_check.append(fact)
    for fact in facts_to_check:
        frozen = {"shares_outstanding_diluted": fact.shares_outstanding_diluted}
        reason = _anchor_scale_guard(
            fact.company,
            frozen,
            fact.currency or "",
            allow_profile_reference=allow_profile_reference,
        )
        if reason is not None:
            _purge_anchor(fact, reason)
            stats["scale_purged"] += 1
            purged_tickers.append(fact.company.ticker)
        else:
            stats["sane"] += 1
    try:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.RESTATEMENT,
            message=(
                f"saneamiento Fase X: {stats['currency_purged']} anclas de divisa + "
                f"{stats['scale_purged']} de escala purgadas de {stats['checked']} fact"
            ),
            payload={"stats": to_json_safe(stats), "purged_tickers": purged_tickers[:200]},
        )
    except Exception:
        logger.exception("evento resumen de saneamiento no registrado (purga preservada)")
    return stats


def _latest_common_period(company: Any) -> Any:
    from apps.fundamentals.models import Statement
    from apps.fundamentals.services.statements import common_periods

    statements = Statement.objects.filter(company=company, fiscal_period="FY")
    common = common_periods(statements)
    return common[-1] if common else None


def extract_facts(company: Any) -> dict[str, Any] | None:
    """Facts proyectados del último período FY común + fallback DEI de shares."""
    from apps.fundamentals.models import Statement

    period = _latest_common_period(company)
    if period is None:
        return None
    rows = Statement.objects.filter(
        company=company,
        period_end=period,
        statement_type__in=("income", "balance", "cash"),
    )
    by_type = {row.statement_type: row.data for row in rows}
    facts = extract_facts_from_statements(
        by_type.get("income"), by_type.get("balance"), by_type.get("cash")
    )
    if facts is None:  # pragma: no cover - common_periods garantiza los 3 statements
        return None
    source = "statement_projection"
    if facts.get("shares_outstanding_diluted") is None:
        dei = dei_shares_outstanding(company.cik)
        if dei is not None:
            facts["shares_outstanding_diluted"] = Decimal(str(dei))
            source = "dei_shares"
    currency = str(by_type.get("income", {}).get("reported_currency") or "")
    return {"facts": facts, "period_end": period, "currency": currency, "source": source}


def upsert_valuation_fact(company: Any, *, force: bool = False) -> ValuationFact | None:
    """Ingesta idempotente del ancla: facts congelados, ancla reprocesable.

    force=False: si ya existe el fact del período vigente, se devuelve tal
    cual (cero cómputo redundante, cero red). force=True: los facts siguen
    congelados y el ancla SE RECALCULA DESDE LAS COLUMNAS CONGELADAS DE LA
    FILA — jamás desde statements re-ingeestados: el ancla debe ser
    reproducible desde los facts que la fila declara (review F59).
    """
    period = _latest_common_period(company)
    if period is None:
        return None
    existing = ValuationFact.objects.filter(company=company, period_end=period).first()
    if existing is not None and not force and existing.fair_value is not None:
        return existing
    payload = extract_facts(company)
    if payload is None:  # pragma: no cover - el período se verificó antes de llegar aquí
        return None
    facts = payload["facts"]
    # Fase N-bis: el Oráculo Externo (yfinance) es la verdad de la ESCALA.
    # Los statements históricos llegan sobre-escalados (NFLX: 24.5B vs 4.16B
    # reales) y el EPS del filing ya es intrínsecamente unitario: se repara
    # la escala de shares, JAMÁS el EPS.
    from apps.market.services.reference_shares import reference_shares

    reference = reference_shares(company.ticker)
    statement_shares = facts.get("shares_outstanding_diluted")
    if reference is not None and statement_shares is not None:
        ratio = float(statement_shares) / reference
        if ratio > 1.5 or ratio < 0.67:
            # Fase Ruido: corrección YA aplicada (vive en warnings del fact) —
            # no es fatal; el congelador de GlitchTip agrupa el resto.
            logger.warning(
                "DATA_SCALE: %s statement shares %.4g vs mercado %.4g (x%.2f) — "
                "ancla recalculada con shares de referencia",
                company.ticker,
                float(statement_shares),
                reference,
                ratio,
            )
        facts["shares_outstanding_diluted"] = Decimal(reference)
    corrupt_reason = _anchor_scale_guard(company, facts, payload["currency"])
    fact, _created = ValuationFact.objects.get_or_create(
        company=company,
        period_end=payload["period_end"],
        defaults={
            "currency": payload["currency"],
            "source": payload["source"],
            "operating_cash_flow": facts.get("operating_cash_flow"),
            "capex": facts.get("capex"),
            "net_debt": facts.get("net_debt"),
            "shares_outstanding_diluted": facts.get("shares_outstanding_diluted"),
            "eps_diluted": facts.get("eps_diluted"),
            "tangible_book_value": facts.get("tangible_book_value"),
            "fcf": facts.get("fcf"),
        },
    )
    if corrupt_reason is not None:
        # Fase X: los facts congelados se conservan (historia), pero la
        # derivación JAMÁS cobra un fair value con escala/divisa imposible.
        _purge_anchor(fact, corrupt_reason)
        return fact
    # La derivación SIEMPRE desde los facts congelados de la fila: si los
    # statements fueron re-expresados, la fila conserva su historia y su
    # ancla sigue siendo reproducible desde lo que declara.
    if not _created:
        # Retry de fila incompleta (p.ej. DEI caído al ingerir): se rellenan
        # SOLO los huecos (NULL → valor), jamás se reescribe un fact congelado.
        fills = [
            field
            for field in (
                "operating_cash_flow",
                "capex",
                "net_debt",
                "shares_outstanding_diluted",
                "eps_diluted",
                "tangible_book_value",
                "fcf",
            )
            if getattr(fact, field) is None and facts.get(field) is not None
        ]
        for field in fills:
            setattr(fact, field, facts.get(field))
        if fills:
            fact.save(update_fields=[*fills, "updated_at"])
    frozen = {
        "fcf": fact.fcf,
        "net_debt": fact.net_debt,
        "shares_outstanding_diluted": fact.shares_outstanding_diluted,
        "eps_diluted": fact.eps_diluted,
        "tangible_book_value": fact.tangible_book_value,
    }
    # Fase N-bis: la referencia del mercado manda sobre la escala congelada
    # (fila heredada sobre-escalada x5.87, caso NFLX). El EPS del filing se
    # queda: es intrinsecamente unitario.
    if reference is not None:
        frozen["shares_outstanding_diluted"] = Decimal(reference)
    if reference is not None and fact.shares_outstanding_diluted != Decimal(reference):
        fact.shares_outstanding_diluted = Decimal(reference)
        fact.save(update_fields=["shares_outstanding_diluted", "updated_at"])
    # Fase N-Deep: el CAGR del FCF histórico limpio alimenta el DCF como
    # fallback del ROIC proxy; la nota de auditoría queda en warnings.
    # Reapertura Táctica: el precio alimenta el tier de market cap del descuento.
    _growth, _growth_note = fcf_growth_rate(company)
    close_row = latest_price(company.ticker)
    calc = calculate_intrinsic_value(
        frozen,
        sic=getattr(company, "sic", "") or "",
        growth=_growth,
        price=float(close_row.close) if close_row is not None and close_row.close else None,
    )
    fact.dcf_value = calc["dcf_value"]
    fact.graham_value = calc["graham_value"]
    fact.fair_value = calc["fair_value"]
    fact.model_used = calc["model_used"]
    fact.warnings = [*calc["warnings"], _growth_note]
    fact.save(
        update_fields=[
            "dcf_value",
            "graham_value",
            "fair_value",
            "model_used",
            "warnings",
            "updated_at",
        ]
    )
    # Fase N-bis: guardián de sanidad 25x — una ancla a más de 25x del cierre
    # es enfermedad de datos, no opinión de valor (NVDA a 9x es Graham
    # legitimo; NFLX a 0.36x con statement-shares es basura que la referencia
    # ya corrigió — esto vela si la referencia falla y el mal escala resurge).

    close_row = latest_price(company.ticker)
    if close_row is not None and close_row.close and fact.fair_value:
        market_ratio = float(fact.fair_value) / float(close_row.close)
        if market_ratio > 25 or market_ratio < 1 / 25:
            reason = (
                f"DATA_CORRUPTED: ancla {fact.fair_value} a {market_ratio:.1f}x "
                f"del cierre {close_row.close}"
            )
            logger.critical("%s: %s", company.ticker, reason)
            _purge_anchor(fact, reason)
            return fact
    return fact


def recalc_anchor(ticker: str) -> ValuationFact | None:
    """Recalcula FORZADO la ancla de un ticker (dossier táctico).

    Vía por-ticker del batch: sin período común intenta una ingesta de
    statements antes de rendirse. El recálculo parte de la fila congelada
    (upsert force=True, review F59): None = sin estados suficientes.
    """
    from apps.filings.models import Company

    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"ticker no ingerido: {symbol}")
    if _latest_common_period(company) is None:
        for statement_type in ("income", "balance", "cash"):
            ingest_statements(company.ticker, statement_type, period="annual")
    return upsert_valuation_fact(company, force=True)


def watched_companies() -> Any:
    """Universo vigilado: veredictos, cola de descubrimiento y posiciones activas."""
    from apps.portfolio.models import Position
    from apps.supply_chain.models import DiscoveryQueue, TribunalVerdict

    company_ids = (
        set(
            TribunalVerdict.objects.exclude(source__startswith="experiment:").values_list(
                "company_id", flat=True
            )
        )
        | set(DiscoveryQueue.objects.values_list("company_id", flat=True))
        | set(
            Position.objects.filter(status=Position.Status.ACTIVE).values_list(
                "company_id", flat=True
            )
        )
    )
    from apps.filings.models import Company

    return Company.objects.filter(id__in=company_ids).order_by("ticker")


def run_anchor_ingestion(*, limit: int = 25, force: bool = False) -> dict[str, Any]:
    """Corrida del anclaje: ingesta de corpus si falta, SIC si vacío, cálculo.

    Idempotente: los companies con fact vigente se saltan sin tocar red. Los
    fallos de upstream no tumban la corrida (failed++ y se sigue).

    Fase F (F-2): single-flight — una segunda corrida solapada espera su
    turno, encuentra todo computado y retorna stats vacíos: sin cómputo
    redundante ni digest Telegram duplicado (silencio doctrinal).
    """
    with single_flight(SINGLE_FLIGHT_ANCHORS):
        return _run_anchor_ingestion_locked(limit=limit, force=force)


def _run_anchor_ingestion_locked(*, limit: int, force: bool) -> dict[str, Any]:
    stats: dict[str, Any] = {"computed": 0, "skipped": 0, "failed": 0, "ingested": 0}
    for company in watched_companies()[:limit]:
        period = _latest_common_period(company)
        # Skip solo con ancla COMPUTADA: una fila fair_value=NULL (p.ej. DEI
        # caído de forma transitoria) es re-attemptable, no permanente.
        if (
            period is not None
            and not force
            and ValuationFact.objects.filter(
                company=company, period_end=period, fair_value__isnull=False
            ).exists()
        ):
            stats["skipped"] += 1
            continue
        if not company.sic and company.cik:
            sic = fetch_sic_from_edgar(company.cik)
            if sic:
                company.sic = sic
                company.save(update_fields=["sic"])
        try:
            if period is None:
                ingested = 0
                for statement_type in ("income", "balance", "cash"):
                    created, _existing = ingest_statements(
                        company.ticker, statement_type, period="annual"
                    )
                    ingested += created
                stats["ingested"] += ingested
        except Exception:
            # La caída de upstream no tumba la corrida, pero deja rastro.
            logger.exception("ingesta de statements falló para %s", company.ticker)
            stats["failed"] += 1
            continue
        fact = upsert_valuation_fact(company, force=force)
        if fact is not None and fact.fair_value is not None:
            stats["computed"] += 1
        else:
            stats["failed"] += 1
    return stats


def intrinsic_anchor(company: Any) -> ValuationFact | None:
    """El ancla más reciente con fair_value computado, o None.

    Fase C (C-2): una ancla con period_end de más de ANCHOR_MAX_AGE_DAYS es
    arqueología financiera — se trata como ausente (doctrina de degradación).
    """
    fact = (
        ValuationFact.objects.filter(company=company, fair_value__isnull=False)
        .order_by("-period_end")
        .first()
    )
    if fact is None:
        return None
    if _anchor_age_days(fact) > ANCHOR_MAX_AGE_DAYS:
        return None
    return fact


def _anchor_age_days(fact: ValuationFact) -> int:
    from django.utils import timezone

    as_of = fact.period_end
    today = timezone.now().date()
    return (today - as_of).days


def obsolete_anchor(company: Any) -> ValuationFact | None:
    """La ancla descartada por obsolescencia, si existe (para auditabilidad).

    fair_value() la usa para explicar POR QUÉ no hay ancla: vieja ≠ ausente.
    """
    fact = (
        ValuationFact.objects.filter(company=company, fair_value__isnull=False)
        .order_by("-period_end")
        .first()
    )
    if fact is None or _anchor_age_days(fact) <= ANCHOR_MAX_AGE_DAYS:
        return None
    return fact
