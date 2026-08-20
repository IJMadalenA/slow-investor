# CLAUDE.md

## gstack

Usar la habilidad /browse de gstack para toda la navegación web. Prohibido usar las herramientas mcp__claude-in-chrome__*.

Habilidades disponibles:

- /office-hours
- /plan-ceo-review
- /plan-eng-review
- /plan-design-review
- /design-consultation
- /design-shotgun
- /design-html
- /review
- /ship
- /aterrizar e implementar
- /canary
- /benchmark
- /navegar
- /conectar-chrome
- /qa
- /qa-only
- /design-review
- /setup-browser-cookies
- /setup-deploy
- /setup-gbrain
- /retro
- /investigar
- /publicar-documento
- /generar-documento
- /códice
- /cso
- /autoplan
- /plan-devex-review
- /devex-review
- /cuidado
- /congelar
- /proteger
- /descongelar
- /gstack-upgrade
- /aprender

## Skill routing

When the user's request matches an available skill, invoke it via the Skill tool. When in doubt, invoke the skill.

Key routing rules:
- Product ideas/brainstorming → invoke /office-hours
- Strategy/scope → invoke /plan-ceo-review
- Architecture → invoke /plan-eng-review
- Design system/plan review → invoke /design-consultation or /plan-design-review
- Full review pipeline → invoke /autoplan
- Bugs/errors → invoke /investigate
- QA/testing site behavior → invoke /qa or /qa-only
- Code review/diff check → invoke /review
- Visual polish → invoke /design-review
- Ship/deploy/PR → invoke /ship or /land-and-deploy
- Save progress → invoke /context-save
- Resume context → invoke /context-restore
- Author a backlog-ready spec/issue → invoke /spec
