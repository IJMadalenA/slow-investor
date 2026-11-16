"""Grounding check del RATIONALE (Fase 76): anti-alucinación numérica post-hoc.

Verificación determinista, SOLO telemetría: extrae las cifras citadas en el
RATIONALE del CIO/Juez y las contrasta contra el haystack que el modelo vio
realmente (informes + memoria del comité). Una cifra cuya NINGUNA
interpretación (dual ES/EN x unidad) aparece en el haystack se registra en el
ledger (SystemEvent Kind.LLM, gate=grounding) — jamás bloquea el veredicto ni
muta el RATIONALE almacenado (doctrina verbatim).

Techos documentados: NO verifica aritmética derivada ("cae 3pp" de 34→31 no es
emparejable); la lectura dual de separadores es permissiva (menos falsos
positivos a cambio de algún falso negativo); verificación SIGNO-CIEGA ("-12,3%"
vs "+12,3%" no se distingue — el flag caza cifras inventadas, no sesgos de
signo); round(·,1) es HALF-EVEN (32.35→32.4 y 32.45→32.4); unidades solo
PEGADAS ("12 m" pierde la m — kill del bug 12-meses→12-millones); años pelados
de 4 dígitos sin unidad se saltan (prosa, no métricas). Refinamiento solo si el
ledger muestra ruido real.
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
# signo se reporta (alpha -12,3% se lee como se escribió). Unidad SOLO pegada
# (sin \s?: "12 m" jamás es 12 millones). (?!\w) al final permite puntuación de
# cierre ("8.2." a fin de frase). Primera alternativa: canónico ES "1.234,56".
_FIGURE_RE = re.compile(
    r"(?<![\w./])"
    r"(?P<sign>-)?"
    r"(?P<num>\d{1,3}(?:[.,]\d{3})+[.,]\d{1,2}|\d{1,3}(?:[.,]\d{3})+(?:\.\d+)?|\d+[.,]\d+|\d+)"
    r"(?P<unit>(?i:%|pp|bps|bn|mm|[mbkx]))?"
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
    """(raw, num, unit) de las cifras significativas. Se saltan: dígitos 0-9
    sueltos sin unidad ("top 3", índices de lista) y años pelados de 4 dígitos
    sin unidad (prosa temporal, no métrica)."""
    figures: list[tuple[str, str, str | None]] = []
    # Las citas [10-K: Item 1A] no son cifras; sin esto el "10" se cuela.
    text = re.sub(r"\[[^\]]*\]", " ", text)
    for match in _FIGURE_RE.finditer(text):
        num = match.group("num")
        unit = match.group("unit")
        if not unit and num.isdigit() and len(num) in (1, 4):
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


def check_grounding(
    ticker: str, rationale: str, haystack: str, company=None, model: str = ""
) -> dict[str, float | int]:
    """Devuelve el score de grounding y registra el evento si hay ruido.

    Silencio = aprobación (sin ruido de ledger). `model` atribuye el payload
    al modelo que dictó el RATIONALE (gobernanza de flota). El llamador
    (run_tribunal) envuelve en try/except: la telemetría jamás rompe la
    corrida.
    """
    from apps.core.models import SystemEvent

    unverified = unverified_figures(rationale, haystack)
    cited = len(_extract_figures(rationale))
    verified = max(cited - len(unverified), 0)
    total = verified + len(unverified)
    if unverified:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.LLM,
            company=company,
            message=(
                f"{ticker}: grounding check — {len(unverified)} cifra(s) no verificada(s) "
                f"en RATIONALE ({verified}/{cited} verificadas)"
            ),
            payload={
                "gate": "grounding",
                "model": model,
                "unverified": unverified[:_MAX_REPORTED],
                "unverified_count": len(unverified),
                "cited": cited,
                "verified": verified,
            },
        )
    return {
        "cited": cited,
        "verified": verified,
        "unverified": len(unverified),
        "score": verified / total if total else 1.0,
    }
