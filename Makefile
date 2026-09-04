# slow-investor — utilidades operativas
#
# Usuarios de servicios locales. Credenciales por defecto sobreescribibles:
#   make superuser DJANGO_USER=yo DJANGO_EMAIL=yo@x DJANGO_PASSWORD=...

DJANGO_USER ?= admin
DJANGO_EMAIL ?= admin@slowinvestor.local
DJANGO_PASSWORD ?= Nerv-2026-Django!

.PHONY: help superuser

help:
	@echo "superuser       — crea (o detecta existente) el superusuario del Admin Django"

superuser:
	@docker compose exec -T web python manage.py shell -c "\
from django.contrib.auth.models import User;\
u, created = User.objects.get_or_create(username='$(DJANGO_USER)', defaults={'email': '$(DJANGO_EMAIL)'});\
u.is_staff = u.is_superuser = True;\
u.set_password('$(DJANGO_PASSWORD)');\
u.save();\
print('✅ creado' if created else 'ℹ️  ya existía — password reseteada')"
