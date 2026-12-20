"""FastAPI API routers."""
from routers.agent import router as agent_router
from routers.auth import router as auth_router
from routers.health import router as health_router
from routers.notifications import router as notifications_router
from routers.orders import router as orders_router
from routers.reschedule import router as reschedule_router
from routers.routes import router as routes_router
from routers.weather import router as weather_router

__all__ = [
    "health_router",
    "auth_router",
    "orders_router",
    "weather_router",
    "reschedule_router",
    "agent_router",
    "notifications_router",
    "routes_router",
]
