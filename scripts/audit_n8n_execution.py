"""Audita una ejecución n8n leyendo execution_data de SQLite (readonly).

Desflattena el IRun flat de n8n y extrae los outputs finales de cada nodo.
Uso: uv run python scripts/audit_n8n_execution.py <execution_id> [nodo...]

Ejemplo: uv run python scripts/audit_n8n_execution.py 45 "Quant Analyst" "CIO Verdict"
"""

import argparse
import json
import subprocess
import sys

DESFLATTEN_JS = r"""
function resolve(v, depth) {
  if (depth > 60) return v;
  if (typeof v === "string" && /^\d+$/.test(v) && Number(v) > 1 && Number(v) < flat.length)
    return resolve(flat[Number(v)], depth + 1);
  if (Array.isArray(v)) return v.map(x => resolve(x, depth));
  if (v && typeof v === "object") {
    const o = {};
    for (const k of Object.keys(v)) o[k] = resolve(v[k], depth);
    return o;
  }
  return v;
}
{
const run = resolve(flat[0], 0);
const rd = run.resultData.runData;
const out = {};
for (const name of NODE_FILTER) {
  if (!rd[name]) { out[name] = null; continue; }
  const last = rd[name].at(-1);
  const main = last && last.data ? last.data.main : null;
  if (!main || !main[0] || !main[0].length) { out[name] = null; continue; }
  const j = main[0].at(-1).json;
  out[name] = j.output !== undefined ? j.output : j;
}
console.log(JSON.stringify(out));
}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Auditar ejecución n8n desde SQLite")
    parser.add_argument("execution_id", type=int)
    parser.add_argument("nodes", nargs="*", help="nodos a extraer (default: todos)")
    args = parser.parse_args()

    read_js = (
        f"const sqlite3 = require('sqlite3');"
        f"const d = new sqlite3.Database('/home/node/.n8n/database.sqlite', sqlite3.OPEN_READONLY);"
        f"const EXEC_ID = {args.execution_id};"
        f"const NODE_FILTER = {json.dumps(args.nodes)};"
        f"d.get('SELECT data FROM execution_data WHERE executionId = ?', [EXEC_ID], (e, row) => {{"
        f"  if (e || !row) {{ console.error('EXEC_NOT_FOUND'); process.exit(1); }}"
        f"  const flat = JSON.parse(row.data);"
        f"  {DESFLATTEN_JS}"
        f"  d.close();"
        f"}});"
    )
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
        input=read_js,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0 or "EXEC_NOT_FOUND" in proc.stderr:
        print(proc.stderr.strip()[:500], file=sys.stderr)
        sys.exit(1)
    outputs = json.loads(proc.stdout.strip().splitlines()[-1])
    for node_name, output in outputs.items():
        print(f"\n==== {node_name} ====")
        print(str(output)[:4000] if output is not None else "(sin output)")


if __name__ == "__main__":
    main()
