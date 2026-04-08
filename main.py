from fastapi import FastAPI
import uvicorn
from core.config import ENV_FILE, settings
from api.ws import router as ws_router
from api.trading_core import router as trading_core_router
from services.bridge_instance import mt5_bridge, broker_bridge, india_broker_bridge
from services.algo_instance import algo_engine
from services.gtt_instance import gtt_engine
from core.price_alert_engine import PriceAlertEngine
from core.quick_trade_bot import QuickTradeBot
from core.database import connect_to_mongo, close_mongo_connection

# Singleton instances
price_alert_engine = PriceAlertEngine(mt5_bridge)
quick_trade_bot = QuickTradeBot(mt5_bridge)


def validate_provider_configuration():
    if not settings.STRICT_BROKER_MODE:
        return

    errors = []
    broker_provider = (settings.BROKER_PROVIDER or "").strip().upper()
    market_data_provider = (settings.MARKET_DATA_PROVIDER or "").strip().upper()

    if broker_provider and not settings.BROKER_BASE_URL:
        errors.append("STRICT_BROKER_MODE requires BROKER_BASE_URL when BROKER_PROVIDER is set.")

    if broker_provider in {"ANGEL_ONE", "ANGELONE", "ANGEL", "SMARTAPI"}:
        missing = [
            key for key, value in {
                "BROKER_API_KEY": settings.BROKER_API_KEY,
                "BROKER_CLIENT_ID": settings.BROKER_CLIENT_ID,
                "BROKER_PIN": settings.BROKER_PIN
            }.items() if not value
        ]
        if missing:
            errors.append(f"STRICT_BROKER_MODE missing India broker credentials: {', '.join(missing)}")

    if market_data_provider not in {"", "MT5", "REFERENCE"} and not settings.MARKET_DATA_BASE_URL:
        errors.append("STRICT_BROKER_MODE requires MARKET_DATA_BASE_URL for non-MT5 market-data providers.")

    if errors:
        raise RuntimeError(" ".join(errors))

app = FastAPI(title=settings.PROJECT_NAME)

@app.on_event("startup")
async def startup_event():
    if ENV_FILE.exists():
        print(f"[ENV] Loaded trade-service config from {ENV_FILE}")
    else:
        print(f"[ENV] No trade-service .env file found at {ENV_FILE}. Falling back to inherited process environment.")

    validate_provider_configuration()
    # 1. Connect to MongoDB
    await connect_to_mongo()
    
    # 2. Init MT5 Isolated Thread
    mt5_bridge.initialize()
    print("MT5 Background Execution Engine Started Successfully.")
    
    # 3. Recover interrupted Algorithms
    await algo_engine.initialize()
    await gtt_engine.initialize()
    await price_alert_engine.initialize()
    await quick_trade_bot.initialize()

@app.on_event("shutdown")
async def shutdown_event():
    mt5_bridge.shutdown()
    await close_mongo_connection()

@app.get("/health")
def health_check():
    return {
        "status": "UP", 
        "service": "trade-service", 
        "worker_alive": mt5_bridge.engine.is_alive(),
        "broker_connected": mt5_bridge.engine.connected,
        "http_broker_configured": broker_bridge.is_configured(),
        "india_broker_configured": india_broker_bridge.is_configured(),
        "india_broker_provider": india_broker_bridge.provider_name() or None,
        "mock_execution_allowed": settings.ALLOW_MOCK_EXECUTION and not settings.STRICT_BROKER_MODE,
        "strict_broker_mode": settings.STRICT_BROKER_MODE
    }

app.include_router(trading_core_router, prefix="/api/trading-core", tags=["trading-core"])
app.include_router(ws_router, prefix="/api/ws", tags=["websocket"])

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=settings.PORT, reload=True)
