"""Validación estructural de los workflows n8n commiteados en n8n_workflows/.

Ataca los 4 bugs históricos que rompieron ejecuciones reales:
- URLs de expresión sin prefijo `=` (literal en vez de interpolación)
- nodos httpRequest sin `method` explícito (GET default → 405 en POST-only)
- jsCode con comillas anidadas (SyntaxError en runtime)
- connections rotas (referencias a nodos inexistentes o índices inválidos)
"""

import json
import subprocess
from pathlib import Path

import pytest

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "n8n_workflows"
ORCHESTRATION_DIR = Path(__file__).resolve().parent.parent / "infrastructure" / "n8n"
LEGACY_DIR = WORKFLOWS_DIR / "legacy"
WORKFLOW_FILES = sorted(WORKFLOWS_DIR.glob("*.json")) + sorted(ORCHESTRATION_DIR.glob("*.json"))


def _load_workflows() -> list[tuple[str, dict]]:
    return [(p.name, json.loads(p.read_text())) for p in WORKFLOW_FILES]


@pytest.fixture(scope="module")
def workflows() -> list[tuple[str, dict]]:
    return _load_workflows()


def test_no_legacy_node_api_in_code_nodes(workflows) -> None:
    """56.e.9: el JS Task Runner no soporta $node[...] ni .item — solo
    $("Name").first(). Este guard impide que se cuelen APIs legacy."""
    for name, data in workflows:
        for node in data["nodes"]:
            js = node.get("parameters", {}).get("jsCode", "")
            assert "$node[" not in js, f"{name}/{node['name']}: usa $node[...] (legacy)"
            for line in js.splitlines():
                assert ".item" not in line or "$(" in line, (
                    f"{name}/{node['name']}: usa .item sin $() (legacy): {line}"
                )


def test_committed_workflows(workflows) -> None:
    """Fase 2 observabilidad: 6 legacy (n8n_workflows/) + 5 de orquestación
    y observabilidad (infrastructure/n8n/); los legacy archivados viven en
    n8n_workflows/legacy/ y no pasan por estos guards."""
    names = {name for name, _ in workflows}
    assert names == {
        "01_lv0900_universo.json",
        "02_lv0930_radar_semantico.json",
        "03_lv1000_outcome_scoring.json",
        "06_lun1130_reporte_semanal.json",
        "04_lv1030_alertas_diarias.json",
        "05_lv1100_recheck_buys.json",
        "07_mie1200_monitor_prudencia.json",
        "08_dom0900_valor_tactica.json",
        "09_dom1000_descubrimiento.json",
        "10_mes1_0930_sweep_mensual.json",
        "10_247_relay_glitchtip.json",
        "11_247_relay_grafana.json",
        "99_error_handler.json",
    }


def test_all_orchestration_workflows_chain_error_handler(workflows) -> None:
    """Los 10 workflows activos apuntan al Error Handler compartido (WF 99);
    solo el propio 99 (es el handler) queda fuera."""
    for name, data in workflows:
        if name == "99_error_handler.json":
            assert "errorWorkflow" not in data["settings"]
            continue
        assert data["settings"].get("errorWorkflow") == "4akp3N42xDOWxbS2", (
            f"{name}: sin Error Handler compartido"
        )


def test_semantic_radar_is_complete_in_django() -> None:
    """Radar V2 (opción B): el ciclo completo vive en Django — el WF 5 es un
    cron + un POST. Los nodos stub del esqueleto antiguo (RSS que solo
    logueaba, filtros passthrough, POST con payload inválido) están
    prohibidos: el radar nunca funcionó con ellos."""
    wf = json.loads((WORKFLOWS_DIR / "02_lv0930_radar_semantico.json").read_text())
    names = [n["name"] for n in wf["nodes"]]
    assert len(wf["nodes"]) == 2
    assert any(n["type"].endswith("scheduleTrigger") for n in wf["nodes"])
    post = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    assert post["parameters"]["url"] == "http://web:8000/api/v1/nlp/radar-scan"
    assert post["parameters"]["options"]["timeout"] == 900000
    assert "RSS Yahoo por ticker" not in names
    assert "Filtrar 48h" not in names
    assert "Ensamblar payload" not in names


def test_observability_provisioning_files_exist() -> None:
    """Fase 3/4: la configuración declarativa del stack PLG vive en el repo —
    Loki, Promtail, Grafana (datasource + dashboards + alerting)."""
    base = Path(__file__).resolve().parent.parent / "infrastructure" / "observability"
    expected = {
        "loki-config.yml",
        "promtail-config.yml",
        "grafana-datasources.yml",
        "grafana-dashboards-provider.yml",
        "grafana-alerting.yml",
        "dashboards/slow-investor-logs.json",
    }
    actual = {str(f.relative_to(base)) for f in base.rglob("*.y*ml")}
    actual |= {str(f.relative_to(base)) for f in base.rglob("*.json")}
    assert expected <= actual, f"falta provisioning declarativo: {expected - actual}"


def test_grafana_relay_uses_env_credentials_and_never_blocks_reception() -> None:
    """Fase 4: el relay Grafana → Telegram replica la doctrina del 13 (env
    credentials + onError continue) y el webhook es grafana-alert."""
    wf = json.loads((ORCHESTRATION_DIR / "11_247_relay_grafana.json").read_text())
    webhook = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook")
    assert webhook["parameters"]["path"] == "grafana-alert"
    telegram = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    assert "$env.TELEGRAM_BOT_TOKEN" in telegram["parameters"]["url"]
    assert telegram.get("onError") == "continueRegularOutput"
    # La alerta provisionada apunta a este webhook (contact point n8n-relay)
    alerting = (ORCHESTRATION_DIR.parent / "observability" / "grafana-alerting.yml").read_text()
    assert "http://n8n:5678/webhook/grafana-alert" in alerting
    assert (
        'expr: \'sum(count_over_time({service="web"} |~ "\\\\[ERROR\\\\]|Traceback" [5m]))\''
        in alerting
    )


def test_glitchtip_relay_uses_env_credentials_and_never_blocks_reception() -> None:
    """Fase 2 observabilidad: el relay GlitchTip → Telegram usa las variables
    de entorno del contenedor n8n (sin credencial Telegram montada) y el fallo
    del envío jamás rompe la recepción del webhook (onError continue)."""
    wf = json.loads((ORCHESTRATION_DIR / "10_247_relay_glitchtip.json").read_text())
    webhook = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook")
    assert webhook["parameters"]["httpMethod"] == "POST"
    assert webhook["parameters"]["path"] == "glitchtip-alert"
    telegram = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    assert "$env.TELEGRAM_BOT_TOKEN" in telegram["parameters"]["url"]
    assert "$env.TELEGRAM_CHAT_ID" in telegram["parameters"]["jsonBody"]
    assert telegram.get("onError") == "continueRegularOutput"


def test_valor_tactica_causal_chain() -> None:
    """WF 11: anclas → blueprints en secuencia inquebrantable (doctrina §35)."""
    wf = json.loads((ORCHESTRATION_DIR / "08_dom0900_valor_tactica.json").read_text())
    connections = wf["connections"]
    chain = [node["node"] for node in connections["Domingo 09:00"]["main"][0]]
    assert chain == ["1 · Anclas intrínsecas (F59)"]
    follow = [node["node"] for node in connections["1 · Anclas intrínsecas (F59)"]["main"][0]]
    assert follow == ["2 · Blueprints tácticos (F58)"]
    # onError por defecto (stop): los nodos NO llevan continueRegularOutput
    for node in wf["nodes"]:
        if node["type"] == "n8n-nodes-base.httpRequest":
            assert node.get("onError") != "continueRegularOutput", (
                f"{node['name']}: la cadena causal no puede continuar en error"
            )


def test_legacy_workflows_are_archived_from_active_dir() -> None:
    """Los 4 legacy siguen versionados (historial) pero fuera del índice activo."""
    legacy = {p.name for p in LEGACY_DIR.glob("*.json")}
    assert legacy == {
        "02_investment_committee.json",
        "03_portfolio_monitor.json",
        "04_ticker_ingestion.json",
    }


def test_nodes_have_unique_names_and_ids(workflows) -> None:
    for name, wf in workflows:
        node_names = [n["name"] for n in wf["nodes"]]
        node_ids = [n["id"] for n in wf["nodes"]]
        assert len(node_names) == len(set(node_names)), f"{name}: nombres de nodo duplicados"
        assert len(node_ids) == len(set(node_ids)), f"{name}: ids de nodo duplicados"


def test_connections_reference_existing_nodes(workflows) -> None:
    for name, wf in workflows:
        node_names = {n["name"] for n in wf["nodes"]}
        for source, targets in wf.get("connections", {}).items():
            assert source in node_names, f"{name}: conexión desde nodo inexistente {source}"
            for _conn_type, bundles in targets.items():
                for bundle in bundles:
                    for entry in bundle:
                        target = entry["node"]
                        assert target in node_names, (
                            f"{name}: conexión a nodo inexistente {target} (desde {source})"
                        )
                        assert isinstance(entry.get("index", 0), int), (
                            f"{name}: índice de conexión inválido {source}→{target}"
                        )


def test_http_request_nodes_have_explicit_method(workflows) -> None:
    """Bug 3d2c79a: sin method, n8n usa GET default → 405 en endpoints POST-only."""
    for name, wf in workflows:
        for node in wf["nodes"]:
            if node["type"] == "n8n-nodes-base.httpRequest":
                assert node["parameters"].get("method"), (
                    f"{name}: nodo {node['name']} sin method explícito"
                )


def test_expression_urls_have_equals_prefix(workflows) -> None:
    """Bug 316f437: URL con {{ }} sin `=` se envía literal (modo fixed)."""
    for name, wf in workflows:
        for node in wf["nodes"]:
            if node["type"] != "n8n-nodes-base.httpRequest":
                continue
            url = node["parameters"].get("url", "")
            if isinstance(url, str) and "{{" in url:
                assert url.startswith("="), (
                    f"{name}: nodo {node['name']} usa {{}} sin prefijo `=` (URL literal)"
                )


def test_code_nodes_js_compiles(workflows) -> None:
    """Bug e941b77: jsCode con comillas anidadas → SyntaxError en runtime.

    n8n ejecuta el jsCode como cuerpo de función; aquí se compila envuelto en
    una función dummy con node --check (node está disponible en la máquina).
    """
    for name, wf in workflows:
        for node in wf["nodes"]:
            if node["type"] != "n8n-nodes-base.code":
                continue
            js = node["parameters"].get("jsCode", "")
            wrapped = f"function run($json, $node, $) {{\n{js}\n}}\n"
            result = subprocess.run(
                ["node", "--check", "-"],
                input=wrapped,
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, (
                f"{name}: jsCode de {node['name']} no compila: {result.stderr.strip()[:300]}"
            )


def test_ticker_ingestion_http_nodes_have_on_error() -> None:
    """El workflow 04 (legacy) debe continuar ante fallos de un paso y reportarlos."""
    path = LEGACY_DIR / "04_ticker_ingestion.json"
    assert path.exists(), "falta n8n_workflows/legacy/04_ticker_ingestion.json"
    wf = json.loads(path.read_text())
    for node in wf["nodes"]:
        if node["type"] == "n8n-nodes-base.httpRequest":
            assert node.get("onError") == "continueRegularOutput", (
                f"04: nodo {node['name']} sin onError continueRegularOutput"
            )


def test_supply_chain_urls_point_internal(workflows) -> None:
    """Los workflows deben apuntar a la red interna compose (web:8000 / mcp:8002)."""
    for name, wf in workflows:
        for node in wf["nodes"]:
            if node["type"] != "n8n-nodes-base.httpRequest":
                continue
            url = node["parameters"].get("url", "")
            if isinstance(url, str) and "http" in url:
                assert "localhost" not in url, (
                    f"{name}: nodo {node['name']} apunta a localhost (debe usar web:/mcp:)"
                )


def test_tribunal_agents_carry_grounding_rule(workflows) -> None:
    """F32.3: los 5 agentes del tribunal viven con la regla anti-alucinación.

    Guarda la fuente de verdad del flujo n8n VIVO (no solo el fallback Python):
    el Devil alucinó un margen del -24.34% contra el 24.0% verificado.
    """
    path = LEGACY_DIR / "02_investment_committee.json"
    assert path.exists(), "falta n8n_workflows/legacy/02_investment_committee.json"
    wf = json.loads(path.read_text())
    agents = {
        node["name"]: node
        for node in wf["nodes"]
        if node["type"] == "@n8n/n8n-nodes-langchain.agent"
        and node["name"]
        in {
            "Quant Analyst",
            "Supply Auditor",
            "Devil's Advocate",
            "Geopolitical Analyst",
            "CIO Verdict",
        }
    }
    assert set(agents) == {
        "Quant Analyst",
        "Supply Auditor",
        "Devil's Advocate",
        "Geopolitical Analyst",
        "CIO Verdict",
    }
    for name, node in agents.items():
        system = node.get("parameters", {}).get("options", {}).get("systemMessage", "")
        assert "CRITICAL GROUNDING RULE" in system, f"02: nodo {name} sin grounding rule"
        assert "Never contradict the verified metrics" in system, name


def test_daily_alerts_syncs_teable_before_alerting(workflows) -> None:
    """F55.1: la cartera se sincroniza ANTES de construir las alertas."""
    wf = next(data for name, data in workflows if name.startswith("04_"))
    nodes = {n["name"]: n for n in wf["nodes"]}
    sync = nodes.get("Sync Teable Positions")
    assert sync is not None, "falta el nodo de sync de Teable"
    assert sync["parameters"]["method"] == "POST"
    assert sync["parameters"]["onError"] == "continueRegularOutput"
    # Orden: cron → sync → alertas
    cron_main = wf["connections"]["Alerts Cron 14:00 L-V"]["main"][0][0]["node"]
    sync_main = wf["connections"]["Sync Teable Positions"]["main"][0][0]["node"]
    assert cron_main == "Sync Teable Positions"
    assert sync_main == "Build & send daily alerts"


def test_radar_v2_runs_every_3_days_with_universe(workflows) -> None:
    """Radar V2 (opción B): corre cada 3 días y el ciclo completo vive en
    Django (universo → RSS → 48h → FinBERT). Sin hardcode de tickers."""
    wf = next((data for name, data in workflows if name.startswith("02_")), None)
    if wf is None:
        pytest.skip("radar v2 aún no commiteado")
    trigger = next(n for n in wf["nodes"] if "scheduleTrigger" in n["type"])
    interval = trigger["parameters"]["rule"]["interval"][0]
    assert interval.get("field") == "days"
    assert "AAPL" not in str(wf["nodes"])  # sin hardcode
    post = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    assert "radar-scan" in post["parameters"]["url"]


def test_recheck_workflow_runs_daily_with_budget_sentinel(workflows) -> None:
    """F55.3-bis: 09 corre DIARIO (el sábado ya no es punto único de fallo);
    el presupuesto semanal lo dicta el endpoint (429) y el Code node es la
    segunda barrera que detiene el ciclo al verlo."""
    wf = next((data for name, data in workflows if name.startswith("05_")), None)
    if wf is None:
        pytest.skip("workflow 09 aún no commiteado")
    trigger = next(n for n in wf["nodes"] if "scheduleTrigger" in n["type"])
    interval = trigger["parameters"]["rule"]["interval"][0]
    assert interval.get("field") == "days"
    code_nodes = [n for n in wf["nodes"] if n["type"].endswith("code")]
    joined = " ".join(n["parameters"].get("jsCode", "") for n in code_nodes)
    assert "presupuesto" in joined


def test_prudence_gate_uses_canonical_iso_week() -> None:
    """Review entrega: el gate debe anclar en el JUEVES de la semana ISO con
    UTC y contar contra el primer jueves (fórmula round). La fórmula previa
    (miércoles + ceil) erraba la paridad en el 67% de los miércoles."""
    wf = json.loads((ORCHESTRATION_DIR / "07_mie1200_monitor_prudencia.json").read_text())
    gate = next(n for n in wf["nodes"] if "semanas ISO impares" in n["name"])
    js = gate["parameters"]["jsCode"]
    assert "- dayNr + 3" in js  # jueves de la semana ISO, no miércoles
    assert "getUTCFullYear" in js  # anclas en UTC
    assert "Date.UTC" in js
    assert "Math.round" in js
    assert "Math.ceil" not in js  # la fórmula errónea prohibida


def test_error_handler_payload_never_omits_required_fields() -> None:
    """Review entrega: si error.message es undefined, JSON.stringify omite la
    clave y Django respondería 422 → el handler moriría sin alertar. El
    jsonBody debe tener fallbacks String(... ?? ...)."""
    wf = json.loads((ORCHESTRATION_DIR / "99_error_handler.json").read_text())
    node = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    body = node["parameters"]["jsonBody"]
    assert "?? " in body
    assert "String(" in body
    for field in ("workflow", "node", "error"):
        assert f"{field}:" in body
