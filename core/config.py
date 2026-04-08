from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"

class Settings(BaseSettings):
    PROJECT_NAME: str = "Trade Service"
    PORT: int = 5002
    MONGO_DB_URL: str = "mongodb://localhost:27017"
    DATABASE_NAME: str = "db_trade"
    REDIS_URL: str = "redis://localhost:6379"
    MT5_LOGIN: int = 0
    MT5_PASSWORD: str = ""
    MT5_SERVER: str = ""
    MT5_TERMINAL_PATH: str = ""
    MT5_TIMEOUT_MS: int = 60000
    MT5_PORTABLE_MODE: bool = False
    ALLOW_MOCK_EXECUTION: bool = True
    STRICT_BROKER_MODE: bool = False
    TRADE_EVENT_STREAM_KEY: str = "trade_events"
    LEGACY_TRADE_FILL_QUEUE_KEY: str = "trade_fills"
    BROKER_PROVIDER: str = ""
    BROKER_BASE_URL: str = ""
    BROKER_API_KEY: str = ""
    BROKER_API_SECRET: str = ""
    BROKER_CLIENT_ID: str = ""
    BROKER_PIN: str = ""
    BROKER_TOTP_SECRET: str = ""
    BROKER_INSTRUMENT_MASTER_URL: str = ""
    BROKER_AUTH_PATH: str = "/session"
    BROKER_ORDER_PATH: str = "/orders"
    BROKER_TRADEBOOK_PATH: str = "/trades"
    BROKER_POSITIONS_PATH: str = "/positions"
    BROKER_HOLDINGS_PATH: str = "/holdings"
    BROKER_CANCEL_PATH: str = "/orders/{order_id}/cancel"
    BROKER_AMEND_PATH: str = "/orders/{order_id}"
    BROKER_ORDERBOOK_PATH: str = "/orders"
    BROKER_SOURCE_ID: str = "WEB"
    BROKER_SESSION_TTL_SECONDS: int = 900
    BROKER_TIMEOUT_SECONDS: float = 8.0
    MARKET_DATA_PROVIDER: str = "MT5"
    MARKET_DATA_BASE_URL: str = ""
    MARKET_DATA_WS_URL: str = ""
    MARKET_DATA_API_KEY: str = ""
    MARKET_DATA_API_SECRET: str = ""
    MARKET_DATA_CLIENT_ID: str = ""
    MARKET_DATA_TOTP_SECRET: str = ""
    MARKET_DATA_INSTRUMENT_MASTER_URL: str = ""
    MARKET_DATA_QUOTE_PATH_TEMPLATE: str = "/quotes/{symbol}"
    MARKET_DATA_HISTORY_PATH_TEMPLATE: str = "/history/{symbol}"
    MARKET_DATA_TIMEOUT_SECONDS: float = 5.0
    MARKET_DATA_CACHE_SECONDS: int = 5

    model_config = SettingsConfigDict(env_file=str(ENV_FILE), env_file_encoding="utf-8", extra="ignore")

settings = Settings()