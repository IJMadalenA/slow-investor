from ninja import NinjaAPI

from apps.core.api import router as core_router
from apps.core.api_orchestration import router as orchestration_router
from apps.filings.api import router as filings_router
from apps.fundamentals.api import router as fundamentals_router
from apps.fundamentals.api_intrinsic import router as intrinsic_router
from apps.market.api import router as market_router
from apps.nlp.api import router as nlp_router
from apps.portfolio.api import router as portfolio_router
from apps.supply_chain.api import router as supply_chain_router
from apps.tactics.api import router as tactics_router
from apps.whales.api import router as whales_router

api = NinjaAPI(title="slow-investor", version="0.1.0")
api.add_router("", core_router)
api.add_router("", orchestration_router)
api.add_router("", filings_router)
api.add_router("", fundamentals_router)
api.add_router("", intrinsic_router)
api.add_router("", supply_chain_router)
api.add_router("", market_router)
api.add_router("", portfolio_router)
api.add_router("", nlp_router)
api.add_router("", whales_router)
api.add_router("", tactics_router)
