# Ecosistema de Observabilidad — Fase 1: Heartbeat (Uptime Kuma)

Monitorización de supervivencia: un contenedor aislado que vigila endpoints y
servicios del stack y alerta por Telegram ante cualquier caída.

Despliegue aislado del compose principal: `docker-compose.observability.yml`
no toca la app — solo se conecta a su red (`slow_investor_default`, externa)
para resolver por DNS de Docker (`web`, `n8n`, `db`, `mcp`, `teable`) y añade
una red propia `observability_network` para futuras fases (Prometheus/Grafana).

---

## 1. Despliegue

```bash
# Levantar el ecosistema de observabilidad (aislado del compose principal)
docker compose -f docker-compose.observability.yml up -d

# Verificar que corre
docker ps --filter name=uptime-kuma

# Verificar la resolución DNS de la red externa (debe responder)
docker exec uptime-kuma ping -c1 web
```

Para detenerlo sin borrar datos:

```bash
docker compose -f docker-compose.observability.yml down
```

El volumen `uptime-kuma-data` persiste la configuración (SQLite): recrear el
contenedor jamás pierde monitores ni notificaciones.

---

## 2. Primer acceso y usuario inicial

1. Abrir `http://localhost:3001`.
2. Pantalla *Initial Setup* → **Create your admin account**:
   - Username y Password (guárdalas en tu gestor de contraseñas).
3. Tras crearla, Kuma entra directo al panel de monitores.

---

## 3. Notificación por Telegram (100% en la UI, sin secretos en código)

### 3.1 Crear el bot (BotFather)

1. En Telegram, hablar con **@BotFather** → `/newbot`.
2. Elegir nombre (p. ej. `Slow Investor Sentinel`) y username que termine en
   `_bot` (p. ej. `slow_investor_sentinel_bot`).
3. BotFather devuelve el **token**: `123456789:AA...xyz`. Cópialo — es el
   secreto que solo vivirá en la UI de Kuma.

### 3.2 Obtener el Chat ID

1. Abrir chat con tu nuevo bot y mandarle **cualquier mensaje** (obligatorio:
   el bot no puede iniciar conversación).
2. Obtener el chat id:

```bash
curl "https://api.telegram.org/bot<TU_TOKEN>/getUpdates"
```

3. En la respuesta JSON, buscar `"chat":{"id":123456789,...}` → ese número es
   el **Chat ID**. (Si el chat es de grupo, el id es negativo: `-100...`.)

### 3.3 Configurar en Uptime Kuma

1. Panel → icono de perfil (abajo a la izquierda) → **Settings** →
   **Notifications** → **Setup Notification**.
2. **Notification Type**: `Telegram`.
3. Rellenar:
   - **Bot Token**: el token de BotFather.
   - **Chat ID**: el número obtenido.
   - **Friendly name**: `Telegram — Slow Investor`.
4. Marcar **Default enabled** y **Apply on all existing monitors** (los futuros
   monitores heredan la notificación automáticamente).
5. Pulsar **Test** → debe llegar un mensaje de prueba a Telegram.

---

## 4. Monitores (5: 3 obligatorios + 2 operativos)

Panel → **+ Add New Monitor**. Todos con: **Heartbeat Interval** `60`,
**Retries** `3`, **Retry Interval** `60`. Los hosts resuelven por DNS de Docker
dentro de `slow_investor_default` (jamás `localhost`: dentro de Kuma es él mismo).

### 4.1 PostgreSQL — TCP Port (obligatorio)

| Campo | Valor |
|---|---|
| Monitor Type | **TCP Port** |
| Friendly Name | `PostgreSQL (db:5432)` |
| Hostname | `db` |
| Port | `5432` |

TCP confirma que el daemon de Postgres está levantado y **escuchando** (ICMP
solo probaría la interfaz de red — y evita conceder `CAP_NET_RAW` a Kuma:
mínimo privilegio).

### 4.2 Django (web) — HTTP (obligatorio)

| Campo | Valor |
|---|---|
| Monitor Type | **HTTP(s)** |
| Friendly Name | `Django (web/health)` |
| URL | `http://web:8000/health` |

Nota: el endpoint real de salud es `GET /health` (el healthcheck oficial del
contenedor `web` usa el mismo). Acepta 200.

### 4.3 n8n — HTTP (obligatorio)

| Campo | Valor |
|---|---|
| Monitor Type | **HTTP(s)** |
| Friendly Name | `n8n (healthz)` |
| URL | `http://n8n:5678/healthz` |

`/healthz` es el healthcheck oficial de la imagen n8n (la raíz `/` redirige al
editor y no es un contrato de salud).

### 4.4 MCP (FastMCP) — HTTP (operativo: herramientas del agente)

| Campo | Valor |
|---|---|
| Monitor Type | **HTTP(s)** |
| Friendly Name | `MCP Server (mcp:8002)` |
| URL | `http://mcp:8002/health` |

Si el MCP no expone `/health`, usar TCP Port en host `mcp`, puerto `8002`.

### 4.5 Teable — HTTP (operativo: base visual del portfolio)

| Campo | Valor |
|---|---|
| Monitor Type | **HTTP(s)** |
| Friendly Name | `Teable (teable:3000)` |
| URL | `http://teable:3000` |

(Aceptar 200/307: Teable redirige a su UI de login.)

---

## 5. Verificar la alerta (prueba de fuego)

```bash
# Tumbar Django
docker compose stop web
# → en ~2 min: alerta "Down" en Telegram
docker compose start web
# → notificación de recuperación ("Up")
```

Si no llega el Telegram: revisar token/chat id en Settings → Notifications →
**Test**, y que hayas hablado al bot al menos una vez (§3.2).

---

## Lección operativa: flap de DNS en el arranque (documentada 2026-08-31)

**Síntoma observado**: Kuma marcó Django como caído con
`connect ECONNREFUSED 127.0.53.53:8000` mientras el servicio estaba sano.

**Causa raíz**: Kuma arrancó antes que `web` durante la recreación del stack →
el DNS embebido de Docker no conocía aún el alias `web` y **reenvió la consulta
al DNS upstream del host**, que respondió `127.0.53.53` (la IP estándar de
"colisión de TLD" — `.web` fue un gTLD candidato). La respuesta basura quedó
cacheada/servida de forma intermitente; los monitores con
`dns.lookup` (Node/getaddrinfo) la sufrían mientras `dns.resolve4` (c-ares)
devolvía la IP correcta.

**Cura**: recrear el contenedor Kuma
(`docker compose -f docker-compose.observability.yml up -d --force-recreate uptime-kuma`)
— o esperar a que expire el TTL del upstream (autocurado observado). Los
monitores NO se tocan; el volumen conserva todo.

**Prevención**: nada que hacer en caliente — es una ventana exclusiva de
arranque. Si tras recrear el stack algún monitor queda en Down con
`127.0.53.53` en el heartbeat, recrear Kuma y verificar en verde.

---

## Arquitectura

```
┌──────────────────────────────────────────────┐
│ slow_investor_default (red de la app)        │
│   db · web · n8n · mcp · teable · searxng    │
└───────────────▲──────────────────────────────┘
                │ DNS + health probes (solo lectura)
┌───────────────┴──────────────────────────────┐
│ observability_network                        │
│   uptime-kuma :3001 → Telegram               │
└──────────────────────────────────────────────┘
```

Kuma solo lee health endpoints de la app; no publica puertos nuevos hacia ella.
La alerta crítica va por Telegram (BotFather), fuera de Django — independiente
del propio sistema que vigila: si Django muere, el centinela sigue vivo y avisa.
