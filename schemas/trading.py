from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from enum import Enum
from datetime import datetime


class AssetClass(str, Enum):
    STOCKS = "STOCKS"
    CRYPTO = "CRYPTO"
    FOREX = "FOREX"
    COMMODITIES = "COMMODITIES"
    FUTURES = "FUTURES"
    OPTIONS = "OPTIONS"
    MUTUAL_FUNDS = "MUTUAL_FUNDS"
    ETFS = "ETFS"
    BONDS = "BONDS"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOP_LOSS = "STOP_LOSS"
    GTT = "GTT"
    BRACKET = "BRACKET"
    COVER = "COVER"
    ICEBERG = "ICEBERG"
    TWAP = "TWAP"
    VWAP = "VWAP"
    BASKET = "BASKET"
    BULK = "BULK"


class OrderDirection(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    UP = "UP"
    DOWN = "DOWN"


class OrderState(str, Enum):
    DRAFT = "draft"
    VALIDATED = "validated"
    ACCEPTED = "accepted"
    ROUTED = "routed"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    SETTLED = "settled"


class InstrumentPayload(BaseModel):
    symbol: str
    asset_class: AssetClass
    venue: str = "MT5"
    exchange: Optional[str] = None
    min_trade_volume: float = 0.01
    max_trade_volume: float = 100.0
    margin_requirement: float = 1.0
    max_leverage: float = 1.0
    supported_order_types: List[str] = []
    tick_size: float = 0.01
    lot_size: float = 1.0
    reference_price: float = 0.0
    quote_provider: str = "MT5"
    broker_metadata: Dict[str, Any] = {}


class QuoteSnapshot(BaseModel):
    symbol: str
    provider: str
    bid: Optional[float] = None
    ask: Optional[float] = None
    last: Optional[float] = None
    as_of: datetime
    stale: bool = False


class BarSnapshot(BaseModel):
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: Optional[float] = 0.0


class OrderPreviewRequest(BaseModel):
    user_id: str
    instrument: InstrumentPayload
    order_type: OrderType
    direction: OrderDirection
    volume: float
    price: Optional[float] = None
    trigger_price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    algo_type: str = "none"
    display_volume: Optional[float] = None
    end_time: Optional[datetime] = None
    time_in_force: str = "DAY"
    product_type: Optional[str] = None
    variety: Optional[str] = None


class OrderPreviewResponse(BaseModel):
    order_type: str
    direction: str
    route_target: str
    state: str
    required_margin: float
    notional_value: float
    reference_price: float
    quote_snapshot: Dict[str, Any]
    warnings: List[str] = []
    broker_workflow: Dict[str, Any] = {}


class CreateOrderCoreRequest(OrderPreviewRequest):
    external_order_id: Optional[str] = None


class CancelOrderCoreRequest(BaseModel):
    ticket: Optional[int] = None
    broker_order_id: Optional[str] = None
    order_type: Optional[str] = None
    state: Optional[str] = None
    venue: Optional[str] = None
    symbol: Optional[str] = None
    asset_class: Optional[AssetClass] = None


class AmendOrderCoreRequest(CreateOrderCoreRequest):
    ticket: Optional[int] = None
    broker_order_id: Optional[str] = None
    current_state: Optional[str] = None


class BasketOrderPreviewRequest(BaseModel):
    user_id: str
    orders: List[OrderPreviewRequest]


class BasketOrderCreateRequest(BaseModel):
    user_id: str
    orders: List[CreateOrderCoreRequest]
