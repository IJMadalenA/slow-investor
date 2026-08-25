"""Compara workflows vivos en n8n (SQLite) con los JSONs commiteados en n8n_workflows/.

Detecta desincronizaciones como la del CIO (update 6 niveles perdido en DB
tras re-import en UI). Compara, por nodo (match por nombre), los campos
críticos: systemMessage, jsCode y parameters de httpRequest/mcpClientTool.

Uso: uv run python scripts/check_n8n_sync.py
Exit code 1 si hay diffs.
"""

import json
import subprocess
import sys
from pathlib import Path

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "n8n_workflows"

# nombre del archivo repo -> nombre del workflow vivo en DB
REPO_TO_LIVE = {
    "01_daily_ingestion.json": "1 - Daily SEC Ingestion + Ratios",
    "02_investment_committee.json": "2 - Investment Committee",
    "03_portfolio_monitor.json": "3 - Portfolio Monitor",
    "04_ticker_ingestion.json": "4 - Ticker Ingestion",
    "05_semantic_radar.json": "5 - Semantic Radar (NLP)",
    "06_score_verdicts.json": "6 - Tribunal Outcome Scoring",
    "07_weekly_report.json": "7 - Weekly Report",
}

CRITICAL_PARAMS = {
    "systemMessage",
    "jsCode",
    "url",
    "method",
    "endpointUrl",
    "serverTransport",
    "model",
    "timeout",
    "includeTools",
}

READ_JS = r"""
const sqlite3 = require("sqlite3");
const d = new sqlite3.Database("/home/node/.n8n/database.sqlite", sqlite3.OPEN_READONLY);
d.all("SELECT name, nodes FROM workflow_entity", (e, rows) => {
  const out = {};
  for (const r of rows) out[r.name] = JSON.parse(r.nodes);
  console.log(JSON.stringify(out));
  d.close();
});
"""


def _critical(node: dict) -> dict:
    """Subconjunto de parameters relevantes para detectar drift.

    `method` ausente en vivo = GET (default del nodo httpRequest): se aplica
    el default antes de comparar para no flaggear equivalencias funcionales.
    """
    params = node.get("parameters", {})
    picked = {}
    for key in CRITICAL_PARAMS:
        if key in params or (key == "method" and node.get("type") == "n8n-nodes-base.httpRequest"):
            value = params.get(key, "GET") if key == "method" else params[key]
            picked[key] = (
                value
                if isinstance(value, (str, int, float, bool))
                else json.dumps(value, sort_keys=True)
            )
    extra = {"type": node.get("type"), "typeVersion": node.get("typeVersion")}
    extra.update(picked)
    return extra


def main() -> None:
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "n8n",
            "sh",
            "-c",
            "cd /usr/local/lib/node_modules/n8n && "
            "APP_ROOT_PATH=/usr/local/lib/node_modules/n8n node",
        ],
        input=READ_JS,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(proc.stderr[:500], file=sys.stderr)
        sys.exit(1)
    live: dict[str, list[dict]] = json.loads(proc.stdout.strip().splitlines()[-1])

    diffs = 0
    for repo_file, live_name in REPO_TO_LIVE.items():
        repo_wf = json.loads((WORKFLOWS_DIR / repo_file).read_text())
        if live_name not in live:
            print(f"[MISSING] {repo_file}: workflow '{live_name}' no existe en n8n")
            diffs += 1
            continue
        repo_by_name = {n["name"]: n for n in repo_wf["nodes"]}
        live_by_name = {n["name"]: n for n in live[live_name]}
        for node_name in sorted(set(repo_by_name) | set(live_by_name)):
            if node_name not in live_by_name:
                print(f"[ONLY-REPO] {repo_file}: nodo '{node_name}' falta en n8n")
                diffs += 1
                continue
            if node_name not in repo_by_name:
                print(f"[ONLY-LIVE] {repo_file}: nodo '{node_name}' solo existe en n8n")
                diffs += 1
                continue
            repo_crit = _critical(repo_by_name[node_name])
            live_crit = _critical(live_by_name[node_name])
            for key in set(repo_crit) | set(live_crit):
                if repo_crit.get(key) != live_crit.get(key):
                    a = str(repo_crit.get(key))[:120]
                    b = str(live_crit.get(key))[:120]
                    print(f"[DRIFT] {repo_file} :: {node_name} :: {key}\n  repo: {a}\n  n8n : {b}")
                    diffs += 1
    if diffs:
        print(f"\n{diffs} diffs encontradas.")
        sys.exit(1)
    print("SYNC OK: todos los workflows vivos coinciden con el repo.")


if __name__ == "__main__":
    main()
