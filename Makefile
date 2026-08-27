# slow-investor — utilidades operativas
#
# Usuarios de servicios locales. Credenciales por defecto sobreescribibles:
#   make teable-user TEABLE_EMAIL=yo@x TEABLE_PASSWORD=...
#   make superuser DJANGO_USER=yo DJANGO_EMAIL=yo@x DJANGO_PASSWORD=...

TEABLE_EMAIL ?= admin_is@localhost.com
TEABLE_PASSWORD ?= q%Gtek#ucDh5Ct3E%GJWbXy89zaBp%h7Nhhg2Zy9*g6mvt0e
TEABLE_HOST ?= http://localhost:8603

DJANGO_USER ?= admin
DJANGO_EMAIL ?= admin@slowinvestor.local
DJANGO_PASSWORD ?= Nerv-2026-Django!

.PHONY: help teable-user superuser sync-positions

help:
	@echo "teable-user     — crea (o detecta existente) el usuario de Teable vía API"
	@echo "superuser       — crea (o detecta existente) el superusuario del Admin Django"
	@echo "sync-positions  — importa los trades de Teable 'Positions' → cartera Django"

# Teable community no tiene CLI de usuarios ni SSO (EE-only): la vía es la API
# de signup. Idempotente: 409 "already registered" = el usuario ya existe.
teable-user:
	@code=$$(curl -s -o /tmp/teable_signup.json -w "%{http_code}" \
		-X POST $(TEABLE_HOST)/api/auth/signup \
		-H "Content-Type: application/json" \
		-d '{"email":"$(TEABLE_EMAIL)","password":"$(TEABLE_PASSWORD)"}'); \
	if [ "$$code" = "200" ] || [ "$$code" = "201" ]; then \
		echo "✅ Usuario Teable creado: $(TEABLE_EMAIL) en $(TEABLE_HOST)"; \
	elif [ "$$code" = "409" ]; then \
		echo "ℹ️  Ya existe: $(TEABLE_EMAIL) (409 already registered)"; \
	else \
		echo "❌ Error $$code:"; cat /tmp/teable_signup.json; echo; exit 1; \
	fi

superuser:
	@docker compose exec -T web python manage.py shell -c "\
from django.contrib.auth.models import User;\
u, created = User.objects.get_or_create(username='$(DJANGO_USER)', defaults={'email': '$(DJANGO_EMAIL)'});\
u.is_staff = u.is_superuser = True;\
u.set_password('$(DJANGO_PASSWORD)');\
u.save();\
print('✅ creado' if created else 'ℹ️  ya existía — password reseteada')"
