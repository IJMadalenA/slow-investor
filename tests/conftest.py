"""Fixtures compartidas de la suite."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from django.contrib.auth.models import User


def pytest_configure(config: pytest.Config) -> None:
    """Guard de aislamiento: los tests jamás deben apuntar a la DB real.

    pytest-django crea una DB `test_` separada; este guard falla al arranque
    si la configuración (TEST.NAME o DATABASE_URL) dejara los tests mirando
    a la misma DB que desarrollo/producción. Más vale un arranque roto que
    una suite escribiendo sobre datos reales.
    """
    from django.conf import settings

    db = settings.DATABASES["default"]
    test_name = db.get("TEST", {}).get("NAME") or f"test_{db['NAME']}"
    if test_name == db["NAME"]:
        pytest.exit(
            f"riesgo de aislamiento roto: la DB de tests ({test_name}) es la misma "
            "que la de desarrollo/producción. Revisa config/settings/test.py.",
            returncode=1,
        )


@pytest.fixture
def admin_user(db) -> User:
    from django.contrib.auth.models import User

    return User.objects.create_superuser("admin", "admin@example.com", "admin-pass")


@pytest.fixture
def funnel_logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Captura trazas del embudo (F35.1).

    El logger "apps" tiene propagate=False en producción (LOGGING en base.py);
    se reactiva temporalmente para que caplog (handler en root) capture.
    """
    apps_logger = logging.getLogger("apps")
    old_propagate = apps_logger.propagate
    apps_logger.propagate = True
    caplog.set_level(logging.INFO, logger="apps")
    yield caplog
    apps_logger.propagate = old_propagate


class RealNetworkAccess(BaseException):
    """Bypassa los `except Exception` de los servicios: un test que toca red
    real muere en voz alta en vez de ser tragado por un fallback."""


@pytest.fixture(autouse=True)
def _blueprint_broker(monkeypatch):
    """Compuerta B (Fase LLM): broker contable para las pólizas tácticas.

    El mundo sano de tests tiene buying_power=$1_000_000: ninguna posición de
    fixture lo cruza (umbral 15% = $150k) y el Juez (Kimi K3) jamás despierta.
    Los tests de la compuerta (test_llm_gates) inyectan su propio broker
    diminuto encima — última escritura gana.
    """
    from apps.tactics.services import blueprint as blueprint_mod

    class _FakeAlpaca:
        def get_account(self) -> dict[str, str]:
            return {"equity": "1000000", "cash": "1000000", "buying_power": "1000000"}

    monkeypatch.setattr(blueprint_mod, "AlpacaService", _FakeAlpaca)


@pytest.fixture(autouse=True)
def _stance_gate_neutral(monkeypatch):
    """Corte S3: el stance del Devil vive en la capa determinista (Jev).

    Sin stub, cada test que delibera pagaría una llamada real a
    /alpha/decisions. NEUTRAL con confianza 0.9 reproduce el default del
    sistema pre-corte (campo ausente/inválido → NEUTRAL) sin detonar el
    evento de banda. Los tests de la compuerta C inyectan su stance encima
    (última escritura gana); los tests de la compuerta misma parchean
    DecisionAgent, no este seam.
    """
    from apps.core.schemas.decision import Answer, FrozenDecision

    def _neutral(quant, supply, geo, devil, *, ticker=""):
        decision = FrozenDecision(
            model="stub",
            provider="stub",
            answers={
                "decision": Answer(
                    type="choice",
                    choice="NEUTRAL",
                    probabilities={"NEUTRAL": 0.9},
                    confidence=0.9,
                )
            },
        )
        return "NEUTRAL", decision

    monkeypatch.setattr("apps.supply_chain.services.tribunal.classify_stance", _neutral)


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """Guard de hermeticidad: los tests jamás tocan la red real.

    Cualquier connect saliente (httpx, urllib, yfinance, openbb...) lanza con
    mensaje claro. Allowlist: la Postgres de tests (localhost/127.0.0.1/db,
    TCP y unix sockets). Un test que pasa hoy gracias a un 404 de SEC con 7s
    de backoff es un test frágil: falla aquí y se mockea en la frontera del
    servicio. Hereda de BaseException a propósito: si un servicio traga
    `except Exception`, el leak NO puede esconderse tras un fallback.
    """
    import socket

    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        if isinstance(address, tuple) and address:
            host = address[0]
            allowed = isinstance(host, str) and (
                host in {"localhost", "db"} or host.startswith("127.") or host == "::1"
            )
            if not allowed:
                raise RealNetworkAccess(
                    f"test toca red real ({host!r}) — mockea en la frontera del servicio"
                )
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)

    real_getaddrinfo = socket.getaddrinfo

    def guarded_getaddrinfo(host, *args, **kwargs):
        """Los leaks también se esconden tras una resolución DNS exitosa."""
        allowed = isinstance(host, str) and (
            host in {"localhost", "db"} or host.startswith("127.") or host == "::1"
        )
        if not allowed:
            raise RealNetworkAccess(
                f"test resuelve DNS real ({host!r}) — mockea en la frontera del servicio"
            )
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


@pytest.fixture(autouse=True)
def _no_market_reference(monkeypatch):
    """Fase N-bis: el Oráculo Externo (yfinance) OFF por defecto — cero red en
    tests. Los tests del Oráculo (test_fase_nbis) lo re-parchean explícitamente."""
    monkeypatch.setattr(
        "apps.market.services.reference_shares.reference_shares",
        lambda ticker: None,
    )


@pytest.fixture(autouse=True)
def _no_alpaca(monkeypatch):
    """Fase A.2+: el constructor de TradingClient resuelve DNS del broker y el
    .env real pone ALPACA_PAPER=True — el broker queda OFF por defecto vía el
    seam _build_client. Los tests que operan el broker inyectan su fake
    encima (última escritura gana); el resto ve 'indisponible'."""

    def _stub() -> None:
        raise RuntimeError("broker Alpaca no disponible en tests — inyecta fake")

    monkeypatch.setattr(
        "apps.broker.alpaca_service.AlpacaService._build_client",
        staticmethod(_stub),
        raising=True,
    )


@pytest.fixture(autouse=True)
def _no_telegram(request, monkeypatch):
    """Telegram OFF por defecto (Fase 1: el alert path vive ahora en más
    servicios — políticos focus incluidos). Los tests que prueban la
    frontera de alertas re-parchean explícitamente y siguen mandando sobre
    este autouse."""
    if request.module.__name__ in {"tests.test_daily_alerts", "tests.test_monitor_command"}:
        return
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: False)


@pytest.fixture(autouse=True)
def _no_sec_dei(monkeypatch):
    """DEI de la SEC OFF: los tests usan CIKs ficticios que hoy cuestan un 404
    real + 7s de backoff por llamada. None es determinista y equivalente al
    resultado actual (excepción tragada). Los tests de DEI re-parchean
    explícitamente en su namespace y siguen mandando sobre este autouse."""
    monkeypatch.setattr(
        "apps.fundamentals.services.intrinsic.dei_shares_outstanding", lambda cik: None
    )
    monkeypatch.setattr("apps.market.services.fair_value.dei_shares_outstanding", lambda cik: None)
    monkeypatch.setattr("apps.market.services.screener.dei_shares_outstanding", lambda cik: None)
    monkeypatch.setattr(
        "apps.fundamentals.services.intrinsic.fetch_sic_from_edgar", lambda cik: None
    )


@pytest.fixture(autouse=True)
def _no_profile_http(request, monkeypatch):
    """fetch_company_profile OFF (mapa SEC de tickers + FMP real: openbb toca
    la red aunque el test mockee por encima). Excepción: tests.test_profile
    prueba la función en sí con fakes de openbb en sys.modules."""
    if request.module.__name__ == "tests.test_profile":
        return
    monkeypatch.setattr("apps.filings.services.profile.fetch_company_profile", lambda ticker: {})


@pytest.fixture(autouse=True)
def _no_searxng(monkeypatch):
    """El brief consulta SearXNG real (http://searxng:8080) al construir la
    seccion de noticias. En el host el hostname ni resuelve (getaddrinfo
    falla y news devuelve []) — verde por accidente del entorno; dentro del
    contenedor conectaria de verdad. Cero red en tests."""
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda *a, **k: [])


@pytest.fixture
def real_dei_via_respx(_no_sec_dei, monkeypatch):
    """Restaura la función DEI real para tests que la ejercitan vía respx
    (transport-level). Depende de _no_sec_dei para ejecutarse DESPUÉS y así
    sobreescribir su parche."""
    from apps.filings.services import dei_shares as dei_mod

    for namespace in (
        "apps.fundamentals.services.intrinsic.dei_shares_outstanding",
        "apps.market.services.fair_value.dei_shares_outstanding",
        "apps.market.services.screener.dei_shares_outstanding",
    ):
        monkeypatch.setattr(namespace, dei_mod.dei_shares_outstanding)
