# Base de datos de tests y aislamiento (Fase 57-Bis)

## Estado real (verificado)

```
uv run pytest                  → DB: test_slow_investor   (creada/destruida por pytest-django)
manage.py shell / comandos     → DB: slow_investor        (datos reales de desarrollo)
```

Los tests **nunca** han tocado la DB de desarrollo: pytest-django (`DJANGO_SETTINGS_MODULE =
config.settings.test` en pyproject.toml) crea una DB `test_` separada en el mismo servidor
Postgres y la destruye al terminar. Cada test corre dentro de una transacción con rollback.

**Corrección del registro**: el incidente "TSTFN" del hardening del Bloque C NO fue
contaminación de la DB real — fue un bug genuino en `centrality_candidates` (filtro de
in-degree aplicado antes de fusionar variantes). El aislamiento ya existía; ahora además
está explícito y blindado.

## Las tres capas de blindaje

1. **`config/settings/test.py`**: `DATABASES["default"]["TEST"] = {"NAME": "test_slow_investor"}`
   — el nombre de la DB de tests es explícito, no un sufijo implícito.
2. **`tests/conftest.py` → `pytest_configure`**: guard de arranque. Si la DB de tests
   resuelta coincidiera con la DB real (p. ej. alguien pone `TEST.NAME = NAME` o rompe el
   settings), la suite **aborta al instante** sin ejecutar un solo test.
3. **Transacciones con rollback** por test (pytest-django `django_db`): estado cero entre
   tests incluso dentro de la DB de tests.

## Comandos

```bash
uv run pytest                        # forma normal — el default de settings basta
uv run pytest --no-cov -q            # rápido, sin cobertura
uv run pytest --create-db            # forzar recreación de test_slow_investor (tras cambiar migraciones)
uv run pytest --reuse-db             # opt-in de velocidad: reutiliza la DB entre corridas
```

El prefijo `DATABASE_URL=postgres://...` que se usaba al invocar pytest **ya no es
necesario**: `config/settings/base.py` tiene un default local y `config/settings/test.py`
fija la DB de tests. Mantener el hábito no rompe nada (la URL solo indica el SERVIDOR;
el nombre de la DB de tests lo decide el TEST.NAME).

## Reglas de convivencia con producción

- Nunca invocar pytest con `DJANGO_SETTINGS_MODULE=config.settings.development` o
  `production`: el settings de test es obligatorio vía pyproject.toml.
- El guard del conftest es la última línea de defensa: si pytest arranca y la DB
  resuelta no empieza por `test_`, la suite muere con mensaje explícito.
- Datos de prueba: solo factories/helpers de `tests/` (`_company`, `_statements`, ...).
  Cargar fixtures de la DB real en los tests está prohibido por diseño.
