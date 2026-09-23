"""Re-export transitorio: el cliente generativo vive en apps.core.services.llm.

Se mantiene esta ruta porque las pruebas la parchean por string
(monkeypatch.setattr sobre apps.supply_chain.services.llm.complete_json).
D3 migrará los importadores a la nueva casa y retirará este módulo.
"""

from apps.core.services.llm import LLMError, complete_json

__all__ = ["LLMError", "complete_json"]
