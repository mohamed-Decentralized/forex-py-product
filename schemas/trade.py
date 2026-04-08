from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime

class OrderRequest(BaseModel):
    user_id: str
    symbol: str
    order_type: str = Field(..., description="'market', 'limit', 'stop'")
    direction: str = Field(..., description="'buy' or 'sell'")
    volume: float
    price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    
    # Algorithmic execution configuration
    algo_type: str = Field(default="none", description="'none', 'iceberg', 'vwap'")
    display_volume: Optional[float] = None
    end_time: Optional[datetime] = None

class OrderResponse(BaseModel):
    status: str
    ticket: Optional[int] = None
    algo_id: Optional[str] = None
    message: Optional[str] = None
    mock: bool = False
