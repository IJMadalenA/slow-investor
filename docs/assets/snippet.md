# svg-forge snippet

Markup for every card in readme-pack.json, in pack order. Copy what you need into your README; image paths start with the out dir exactly as given (.).

```html
<picture>
  <source media="(min-width: 1012px)" srcset="./hero.svg">
  <img alt="slow-investor: motor de inversión deep value con un tribunal multi-agente que mide sus veredictos contra SPY" src="./hero-mobile.svg" width="840">
</picture>

<picture>
  <source media="(min-width: 1012px)" srcset="./pipeline.svg">
  <img alt="Arquitectura: fuentes SEC y de mercado alimentan Postgres, el scoring determinista y el Tribunal; la decisión pasa a tácticas y broker paper, y el outcome vuelve al scoring" src="./pipeline-mobile.svg" width="840">
</picture>

<picture>
  <source media="(min-width: 1012px)" srcset="./tribunal.svg">
  <img alt="Flujo del Tribunal: Quant, Supply y Geo informan al Devil&#x27;s Advocate, que pasa la tesis al CIO; el Juez emite el veredicto de seis niveles y puede escalar de vuelta al CIO" src="./tribunal-mobile.svg" width="840">
</picture>
```
