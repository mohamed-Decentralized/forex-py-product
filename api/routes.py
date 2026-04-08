from fastapi import APIRouter, HTTPException
from schemas.trade import OrderRequest, OrderResponse
from services.bridge_instance import mt5_bridge
from services.algo_instance import algo_engine
from services.gtt_instance import gtt_engine
from pydantic import BaseModel

router = APIRouter()

class QuickTradeRequest(BaseModel):
    user_id: str
    asset: str
    direction: str
    amount: float
    duration_seconds: int

@router.post("/quick-trade")
async def place_quick_trade(trade: QuickTradeRequest):
    price_info = await mt5_bridge.get_market_prices(trade.asset)
    return {
        "status": "pending",
        "trade": {
            "user": trade.user_id,
            "asset": trade.asset,
            "direction": trade.direction,
            "entry_price": price_info['ask'] if trade.direction == 'up' else price_info['bid'],
            "amount": trade.amount,
            "duration": trade.duration_seconds
        },
        "message": "Quick trade placed. Awaiting internal engine settlement."
    }

@router.post("/order", response_model=OrderResponse)
async def place_mt5_order(order: OrderRequest):
    # Detect if user requested Institutional Algorithmic Execution
    if order.algo_type and order.algo_type.lower() != "none":
        algo_id = await algo_engine.start_new_algo(order)
        return OrderResponse(
            status="pending_algo",
            algo_id=algo_id,
            message=f"{order.algo_type.capitalize()} algorithm deployed to the Execution Engine."
        )

    if order.order_type.lower() == "gtt":
        if not order.price:
            raise HTTPException(status_code=400, detail="GTT orders require a trigger price")
        gtt_id = await gtt_engine.register_gtt_order(order)
        return OrderResponse(
            status="pending_gtt",
            algo_id=gtt_id,
            message="GTT Order is structurally resting in database."
        )

    # Standard instant order execution mapping to MT5
    result = await mt5_bridge.place_order(
        symbol=order.symbol,
        order_type=order.order_type,
        direction=order.direction,
        volume=order.volume,
        price=order.price,
        sl=order.sl,
        tp=order.tp,
        user_id=order.user_id
    )
    
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result["message"])
        
    return OrderResponse(**result)

import asyncio
class BulkOrderRequest(BaseModel):
    user_id: str
    orders: list

@router.post("/execute_bulk")
async def execute_bulk(req: BulkOrderRequest):
    results = []
    tasks = []
    for o in req.orders:
        tasks.append(mt5_bridge.place_order(
            symbol=o.get("symbol"),
            order_type=o.get("order_type", "market"),
            direction=o.get("direction", "buy"),
            volume=o.get("volume"),
            price=o.get("price"),
            sl=o.get("sl"),
            tp=o.get("tp"),
            user_id=req.user_id
        ))
    
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    
    for idx, out in enumerate(outcomes):
        if isinstance(out, Exception):
            results.append({"req": req.orders[idx], "status": "failed", "error": str(out)})
        else:
            results.append({"req": req.orders[idx], "status": out.get("status"), "ticket": out.get("ticket")})
            
    return {"status": "success", "results": results}

@router.get("/price/{symbol}")
async def get_price(symbol: str):
    info = await mt5_bridge.get_market_prices(symbol)
    if not info:
        raise HTTPException(status_code=404, detail="Symbol not found")
    return info
