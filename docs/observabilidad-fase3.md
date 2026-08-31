# Ecosistema de Observabilidad — Fase 3: Logs Centralizados (Stack PLG)

Erradicar la lectura de logs contenedor por contenedor: **Promtail** raspe el
stdout/stderr de TODOS los contenedores compose de la máquina (vía docker.sock,
solo lectura), **Loki** los indexa y **Grafana** los pone a un clic — con
filtrado por servicio, stream y proyecto compose.

Mínima superficie: solo Grafana expone puerto al host (`3002`). Loki y Promtail
son internos, sin puertos. Los logs viven 30 días (retención configurada).

---

## 1. Despliegue

```bash
docker compose -f docker-compose.observability.yml up -d
# Verificar: los tres en healthy/up
docker ps --filter name=loki --filter name=promtail --filter name=grafana
```

Los servicios nuevos:

| Contenedor | Rol | Puertos al host |
|---|---|---|
| `loki` | Indexación y almacenamiento de logs (retención 30d) | **ninguno** |
| `promtail` | Descubre contenedores vía docker.sock (ro) y empuja a Loki | **ninguno** |
| `grafana` | Panel de exploración de logs | `3002:3000` |

Configuración declarativa (nada a mano en cada arranque):
- `infrastructure/observability/loki-config.yml` — single-node, TSDB, 30d.
- `infrastructure/observability/promtail-config.yml` — `docker_sd_configs` con
  labels: `container`, `service`, `compose_project`, `stream`.
- `infrastructure/observability/grafana-datasources.yml` — datasource Loki
  (`http://loki:3100`) autoprovisionado como origen por defecto.

---

## 2. Primer acceso a Grafana

1. Abrir `http://localhost:3002`.
2. Usuario `admin` / contraseña `admin` → **Grafana obliga a cambiarla** en el
   primer login (elige una y guárdala en tu gestor).
3. El datasource **Loki** ya está configurado (provisionado al arrancar).

---

## 3. Explorar logs (2 líneas)

1. Menú lateral → **Explore** → seleccionar datasource **Loki**.
2. Query de ejemplo: `{service="web"}` → logs en vivo de Django. Filtra por
   contenedor con `{container=~".*-web-1"}`, por stdout/stderr con
   `{service="web", stream="stderr"}`, o por proyecto con
   `{compose_project="slow_investor"}`.

El botón **Live** (arriba a la derecha de Explore) hace tail en tiempo real.

---

## 4. Verificación (ya validada en el despliegue)

```bash
# Labels indexadas por Loki
docker exec uptime-kuma curl -s http://loki:3100/loki/api/v1/labels
# → ["compose_project","container","service","service_name","stream"]

# Logs en vivo de Django, consultados desde la red interna
docker exec uptime-kuma curl -s \
  'http://loki:3100/loki/api/v1/query_range' \
  --data-urlencode 'query={service="web"}' --data-urlencode 'limit=3'
```

Promtail descubre automáticamente cualquier contenedor compose nuevo
(refresh 5s): levantar un servicio nuevo lo hace consultable sin tocar nada.

---

## Arquitectura

```
┌────────────────────────────────────────────────────┐
│ TODOS los contenedores compose (stdout/stderr)     │
│   slow_investor · observability · otros stacks     │
└───────────────▲────────────────────────────────────┘
                │ docker.sock (ro) — docker_sd, refresh 5s
┌───────────────┴────────────────────────────────────┐
│ observability_network                              │
│   promtail → loki (30d retención, sin puertos)     │
│   grafana (host:3002) ◄── datasource Loki          │
│   uptime-kuma (host:3001) · glitchtip (host:8604)  │
└────────────────────────────────────────────────────┘
```

Superficie expuesta al host tras 3 fases: `3001` (Kuma) · `8604` (GlitchTip) ·
`3002` (Grafana). Todo lo demás interno.
