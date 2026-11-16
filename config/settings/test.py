from .development import *

# Aislamiento de datos (F57-Bis): los tests JAMÁS tocan la DB de desarrollo o
# producción. pytest-django crea/destruye esta DB en cada corrida; el nombre
# explícito permite que el guard de tests/conftest.py falle rápido si alguien
# rompe la configuración.
# ty: ignore[invalid-assignment]  # el dict de Django acepta claves extra (TEST)
DATABASES["default"]["TEST"] = {"NAME": "test_slow_investor"}  # noqa: F405  # star-import del settings base

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# El flag de congelación vive en el .env del operador; los tests deben partir
# del comportamiento normal y activarlo solo con override_settings.
TACTICAL_BUY_PAUSED = False
