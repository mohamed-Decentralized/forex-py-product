from typing import Optional

from fastapi import APIRouter, Query
from core.config import settings
from schemas.trading import (
    InstrumentPayload,
    OrderPreviewRequest,
    CreateOrderCoreRequest,
    CancelOrderCoreRequest,
    AmendOrderCoreRequest,
    BasketOrderPreviewRequest,
    BasketOrderCreateRequest,
)
from core.market_data_service import market_data_service
from core.trading_core import (
    preview_order,
    place_order,
    cancel_order,
    amend_order,
    fetch_broker_orders,
    fetch_broker_trades,
    fetch_broker_positions,
    fetch_broker_holdings,
    fetch_broker_instrument_master
)
from services.bridge_instance import mt5_bridge, broker_bridge, india_broker_bridge

router = APIRouter()


@router.get("/quotes/health")
async def get_quote_provider_health():
    return market_data_service.get_provider_health()


@router.get("/quotes/{symbol}")
async def get_quote(
    symbol: str,
    asset_class: str = Query("FOREX"),
    reference_price: float = Query(0.0),
    venue: str = Query("MT5"),
    exchange: Optional[str] = Query(default=None),
    quote_provider: str = Query("MT5")
):
    instrument = InstrumentPayload(
        symbol=symbol.upper(),
        asset_class=asset_class.upper(),
        reference_price=reference_price,
        venue=venue,
        exchange=exchange,
        quote_provider=quote_provider
    )
    quote = await market_data_service.get_quote(instrument)
    return quote.dict()


@router.get("/chart/history/{symbol}")
async def get_chart_history(
    symbol: str,
    asset_class: str = Query("FOREX"),
    reference_price: float = Query(0.0),
    venue: str = Query("MT5"),
    exchange: Optional[str] = Query(default=None),
    quote_provider: str = Query("MT5"),
    resolution: str = Query("15"),
    from_ts: int = Query(0),
    to_ts: int = Query(0),
    count_back: int = Query(300)
):
    instrument = InstrumentPayload(
        symbol=symbol.upper(),
        asset_class=asset_class.upper(),
        reference_price=reference_price,
        venue=venue,
        exchange=exchange,
        quote_provider=quote_provider
    )
    bars = await market_data_service.get_history(
        instrument=instrument,
        resolution=resolution,
        from_ts=from_ts,
        to_ts=to_ts,
        count_back=count_back
    )
    return {
        "symbol": instrument.symbol,
        "resolution": resolution,
        "bars": [bar.dict() for bar in bars],
        "no_data": len(bars) == 0
    }


@router.post("/orders/preview")
async def preview_trade_order(request: OrderPreviewRequest):
    response = await preview_order(request)
    return response.dict()


@router.post("/orders")
async def create_trade_order(request: CreateOrderCoreRequest):
    return await place_order(request)


@router.post("/orders/{order_id}/cancel")
async def cancel_trade_order(order_id: str, request: CancelOrderCoreRequest):
    result = await cancel_order(
        ticket=request.ticket,
        order_type=request.order_type or "market",
        venue=request.venue or "MT5",
        broker_order_id=request.broker_order_id
    )
    result["order_id"] = order_id
    return result


@router.post("/orders/{order_id}/amend")
async def amend_trade_order(order_id: str, request: AmendOrderCoreRequest):
    result = await amend_order(request)
    result["order_id"] = order_id
    return result


@router.get("/broker/orders")
async def get_broker_orders(
    venue: Optional[str] = Query(default=None),
    exchange: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None)
):
    return await fetch_broker_orders(venue=venue, exchange=exchange, symbol=symbol)


@router.get("/broker/trades")
async def get_broker_trades(
    venue: Optional[str] = Query(default=None),
    exchange: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None)
):
    return await fetch_broker_trades(venue=venue, exchange=exchange, symbol=symbol)


@router.get("/broker/positions")
async def get_broker_positions(
    venue: Optional[str] = Query(default=None),
    exchange: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None)
):
    return await fetch_broker_positions(venue=venue, exchange=exchange, symbol=symbol)


@router.get("/broker/holdings")
async def get_broker_holdings(
    venue: Optional[str] = Query(default=None),
    exchange: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None)
):
    return await fetch_broker_holdings(venue=venue, exchange=exchange, symbol=symbol)


@router.get("/broker/instrument-master")
async def get_broker_instrument_master(
    venue: Optional[str] = Query(default=None),
    exchange: Optional[str] = Query(default=None)
):
    return await fetch_broker_instrument_master(venue=venue, exchange=exchange)


@router.post("/baskets/preview")
async def preview_trade_basket(request: BasketOrderPreviewRequest):
    previews = []
    total_margin = 0.0
    total_notional = 0.0
    for order in request.orders:
        preview = await preview_order(order)
        previews.append(preview.dict())
        total_margin += preview.required_margin
        total_notional += preview.notional_value

    return {
        "previews": previews,
        "totals": {
            "required_margin": round(total_margin, 8),
            "notional_value": round(total_notional, 8)
        }
    }


@router.post("/baskets")
async def create_trade_basket(request: BasketOrderCreateRequest):
    results = []
    for order in request.orders:
        result = await place_order(order)
        results.append(result)

    return {
        "status": "accepted",
        "count": len(results),
        "results": results
    }


@router.get("/health")
async def trading_core_health():
    return {
        "status": "UP",
        "service": "trading-core",
        "broker": {
            "provider": india_broker_bridge.provider_name() or broker_bridge.provider_name(),
            "configured": broker_bridge.is_configured() or india_broker_bridge.is_configured(),
            "strictMode": settings.STRICT_BROKER_MODE,
            "mockAllowed": settings.ALLOW_MOCK_EXECUTION and not settings.STRICT_BROKER_MODE,
            "supportsOrders": True,
            "supportsTrades": True,
            "supportsPositions": True,
            "supportsHoldings": True,
            "supportsInstrumentMaster": True,
            "httpConfigured": broker_bridge.is_configured(),
            "indiaConfigured": india_broker_bridge.is_configured(),
            "indiaProvider": india_broker_bridge.provider_name() or None,
            "mt5Connected": bool(mt5_bridge.engine.connected),
            "mt5WorkerAlive": bool(mt5_bridge.engine.is_alive())
        },
        "marketData": market_data_service.get_provider_health()
    }
