"""Tests del extractor de universo S&P 400/600 (F32.2)."""

from __future__ import annotations

from io import StringIO

import httpx
import respx
from django.core.management import call_command

from apps.market.management.commands import fetch_universe as cmd

SP400_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
SP600_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"


def _table(rows: list[str]) -> str:
    header = (
        '<table class="wikitable sortable" id="constituents">'
        "<tr><th>Symbol</th><th>Security</th><th>GICS Sector</th></tr>"
    )
    body = "".join(
        f"<tr><td><a href='/x'>{sym}</a></td><td>Name {sym}</td><td>Industrials</td></tr>"
        for sym in rows
    )
    return header + body + "</table>"


def test_extract_symbols_normalizes_and_filters() -> None:
    html_page = (
        "<html><body>"
        + _table(["MMM", "BRK.B", "BF.B", "1ABC"])
        + "<tr><td></td></tr>"  # fila huérfana de ruido
        + "</body></html>"
    )
    symbols = cmd.extract_symbols(html_page)
    assert "MMM" in symbols
    assert "BRK-B" in symbols
    assert "BF-B" in symbols
    assert "1ABC" not in symbols  # no empieza por letra


def test_extract_symbols_empty_without_table() -> None:
    assert cmd.extract_symbols("<html><body>sin tablas</body></html>") == []


@respx.mock
def test_build_universe_merges_and_dedupes() -> None:
    respx.get(SP400_URL).mock(return_value=httpx.Response(200, text=_table(["MMM", "BRK.B", "X"])))
    respx.get(SP600_URL).mock(return_value=httpx.Response(200, text=_table(["X", "BF.B", "ABC"])))
    data = cmd.build_universe()
    assert data["sp400"] == ["MMM", "BRK-B", "X"]
    assert data["sp600"] == ["X", "BF-B", "ABC"]
    assert data["merged"] == ["ABC", "BF-B", "BRK-B", "MMM", "X"]
    for route in respx.calls:
        assert route.request.headers["User-Agent"].startswith("SlowInvestorResearch/")


@respx.mock
def test_fetch_universe_command_writes_file(tmp_path) -> None:
    respx.get(SP400_URL).mock(return_value=httpx.Response(200, text=_table(["MMM"])))
    respx.get(SP600_URL).mock(return_value=httpx.Response(200, text=_table(["ABC"])))
    out_path = tmp_path / "universe.txt"
    out = StringIO()
    call_command("fetch_universe", output=str(out_path), stdout=out)
    text = out.getvalue()
    assert "S&P 400: 1 tickers" in text
    assert "Total deduplicado: 2 tickers" in text
    assert "Warning" in text  # 2 != 1000
    assert out_path.read_text() == "ABC\nMMM\n"
