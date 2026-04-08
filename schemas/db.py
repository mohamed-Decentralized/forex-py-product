from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List
from datetime import datetime

class AlgoOrderState(BaseModel):
    algo_id: str
    user_id: str
    symbol: str
    order_type: str
    direction: str
    total_volume: float
    executed_volume: float = 0.0
    remaining_volume: float
    price: Optional[float] = None
    algo_type: str
    display_volume: Optional[float] = None
    end_time: Optional[datetime] = None
    status: str = "active" # active, completed, cancelled, error
    child_tickets: List[int] = []
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
