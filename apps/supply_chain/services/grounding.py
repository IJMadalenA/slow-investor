"""Grounding check del RATIONALE (Fase 76): anti-alucinación numérica post-hoc.

Verificación determinista, SOLO telemetría: extrae las cifras citadas en el
RATIONALE del CIO/Juez y las contrasta contra el haystack que el modelo vio
realmente (informes + memoria del comité). Una cifra cuya NINGUNA
interpretación (dual ES/EN x unidad) aparece en el haystack se registra en el
ledger (SystemEvent Kind.LLM, gate=grounding) — jamás bloquea el veredicto ni
muta el RATIONALE almacenado (doctrina verbatim).

Techos documentados: NO verifica aritmética derivada ("cae 3pp" de 34→31 no es
emparejable); la lectura dual de separadores es permissiva (menos falsos
positivos a cambio de algún falso negativo). Refinamiento solo si el ledger
muestra ruido real.
"""

from __future__ import annotations

import re
from contextlib import suppress
from decimal import Decimal, InvalidOperation

_TOLERANCE = Decimal("0.05")
_MAX_REPORTED = 5

_UNIT_MULT = {
    "": Decimal(1),
    "%": Decimal(1),
    "pp": Decimal(1),
    "bps": Decimal(1),
    "x": Decimal(1),
    "k": Decimal(10) ** 3,
    "m": Decimal(10) ** 6,
    "mm": Decimal(10) ** 6,
    "b": Decimal(10) ** 9,
    "bn": Decimal(10) ** 9,
}

# (?<![\w./]): no pegado a letras (FY2025) ni a puntos/barras. Sin "-" en la
# exclusión: "-3pp" (cambio negativo) es exactamente lo que hay que cazar, y el
# signo se reporta (alpha -12,3% se lee como se escribió). (?!\w) al final
# permite puntuación de cierre ("8.2." a fin de frase).
_FIGURE_RE = re.compile(
    r"(?<![\w./])"
    r"(?P<sign>-)?"
    r"(?P<num>\d{1,3}(?:[.,]\d{3})+(?:\.\d+)?|\d+[.,]\d+|\d+)"
    r"\s?(?P<unit>(?i:%|pp|bps|bn|mm|[mbkx]))?"
    r"(?!\w)"
)


def _figure_values(num: str, unit: str | None) -> set[Decimal]:
    """Lectura dual ES/EN x multiplicador de unidad.

    "32,4" → {32.4}; "8.2" → {8.2}; "1.234" → {1234, 1.234} (ambiguo);
    "1,234.56" → {1234.56}; "1.2B" → {1.2e9}.
    """
    mult = _UNIT_MULT.get((unit or "").lower(), Decimal(1))
    parts = re.split(r"[.,]", num)
    values: set[Decimal] = set()

    def _add(raw: str) -> None:
        with suppress(InvalidOperation):  # num viene del regex: siempre parsea
            values.add(Decimal(raw) * mult)

    if len(parts) == 1:
        _add(num)
    elif len(parts[-1]) == 3:
        # Último tramo de 3 dígitos: millares ("1.234" ES) o decimal largo
        # ("1.234" EN) — ambiguo, lectura dual.
        _add(num.replace(",", ""))
        _add(num.replace(".", "").replace(",", "."))
    else:
        # 1-2 dígitos al final: separador decimal inequívoco ("32,4" / "1,234.56").
        _add("".join(parts[:-1]) + "." + parts[-1])
    return values


def _matches(candidate: Decimal, known: list[Decimal]) -> bool:
    for value in known:
        if (
            candidate == value
            or abs(candidate - value) <= _TOLERANCE
            or round(candidate, 1) == round(value, 1)
        ):
            return True
    return False


def _extract_figures(text: str) -> list[tuple[str, str, str | None]]:
    """(raw, num, unit) de las cifras significativas. Dígitos 0-9 sueltos sin
    unidad se saltan: "top 3 proveedores" e índices de lista no se verifican."""
    figures: list[tuple[str, str, str | None]] = []
    for match in _FIGURE_RE.finditer(text):
        num = match.group("num")
        unit = match.group("unit")
        if not unit and num.isdigit() and len(num) == 1:
            continue
        figures.append((match.group(0).strip(), num, unit))
    return figures


def unverified_figures(rationale: str, haystack: str) -> list[str]:
    """Cifras del rationale cuya ninguna interpretación aparece en el haystack."""
    if not rationale.strip():
        return []
    known = [
        value
        for _raw, num, unit in _extract_figures(haystack)
        for value in _figure_values(num, unit)
    ]
    unverified: list[str] = []
    for raw, num, unit in _extract_figures(rationale):
        if all(not _matches(value, known) for value in _figure_values(num, unit)):
            unverified.append(raw)
    return unverified


def check_grounding(ticker: str, rationale: str, haystack: str, company=None) -> None:
    """SystemEvent (Kind.LLM, gate=grounding) si hay cifras no verificadas.

    Silencio = aprobación (sin ruido de ledger). El llamador (run_tribunal)
    envuelve en try/except: la telemetría jamás rompe la corrida.
    """
    from apps.core.models import SystemEvent

    unverified = unverified_figures(rationale, haystack)
    if not unverified:
        return
    cited = len(_extract_figures(rationale))
    SystemEvent.objects.create(
        kind=SystemEvent.Kind.LLM,
        company=company,
        message=(
            f"{ticker}: grounding check — {len(unverified)} cifra(s) no verificada(s) "
            f"en RATIONALE ({cited} citadas)"
        ),
        payload={
            "gate": "grounding",
            "unverified": unverified[:_MAX_REPORTED],
            "unverified_count": len(unverified),
            "cited": cited,
        },
    )
