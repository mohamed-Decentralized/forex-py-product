from types import SimpleNamespace
try:
    from fastapi import HTTPException
except ImportError:
    class HTTPException(Exception):
        def __init__(self, status_code: int, detail: str):
            self.status_code = status_code
            self.detail = detail
            super().__init__(detail)

from schemas.trading import (
    AssetClass,
    OrderType,
    OrderDirection,
    OrderState,
    OrderPreviewRequest,
    OrderPreviewResponse,
    CreateOrderCoreRequest,
    AmendOrderCoreRequest,
)
from core.market_data_service import market_data_service
from services.bridge_instance import mt5_bridge, broker_bridge, india_broker_bridge
from services.algo_instance import algo_engine
from services.gtt_instance import gtt_engine


PENDING_ORDER_TYPES = {OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LOSS}
ALGO_ORDER_TYPES = {OrderType.ICEBERG, OrderType.TWAP, OrderType.VWAP}

DEFAULT_ORDER_TYPES = {
    AssetClass.STOCKS: {"MARKET", "LIMIT", "STOP", "GTT", "BASKET", "BULK"},
    AssetClass.CRYPTO: {"MARKET", "LIMIT", "STOP", "GTT", "ICEBERG", "TWAP", "VWAP", "BASKET", "BULK"},
    AssetClass.FOREX: {"MARKET", "LIMIT", "STOP", "GTT", "BRACKET", "COVER", "ICEBERG", "TWAP", "VWAP", "BASKET", "BULK"},
    AssetClass.COMMODITIES: {"MARKET", "LIMIT", "STOP", "GTT", "BRACKET", "COVER", "ICEBERG", "TWAP", "VWAP", "BASKET", "BULK"},
    AssetClass.FUTURES: {"MARKET", "LIMIT", "STOP", "GTT", "BRACKET", "COVER", "ICEBERG", "TWAP", "VWAP", "BASKET", "BULK"},
    AssetClass.OPTIONS: {"MARKET", "LIMIT", "STOP", "GTT", "BRACKET", "COVER", "BASKET", "BULK"},
    AssetClass.MUTUAL_FUNDS: {"MARKET", "BASKET", "BULK"},
    AssetClass.ETFS: {"MARKET", "LIMIT", "STOP", "GTT", "BASKET", "BULK"},
    AssetClass.BONDS: {"MARKET", "LIMIT", "BASKET", "BULK"},
}

MT5_VENUES = {"MT5", "METATRADER", "METATRADER5"}
INDIA_SUPPORTED_PRODUCT_TYPES = {
    AssetClass.STOCKS: {"DELIVERY", "INTRADAY"},
    AssetClass.ETFS: {"DELIVERY", "INTRADAY"},
    AssetClass.FUTURES: {"CARRYFORWARD", "INTRADAY"},
    AssetClass.OPTIONS: {"CARRYFORWARD", "INTRADAY"},
    AssetClass.COMMODITIES: {"CARRYFORWARD", "INTRADAY"},
    AssetClass.BONDS: {"DELIVERY"},
    AssetClass.MUTUAL_FUNDS: {"DELIVERY"}
}
INDIA_SUPPORTED_VARIETIES = {"NORMAL", "STOPLOSS", "AMO", "ROBO"}
INDIA_SUPPORTED_VALIDITIES = {"DAY", "IOC"}
MUTUAL_FUND_SUPPORTED_ORDER_TYPES = {OrderType.MARKET, OrderType.BASKET, OrderType.BULK}
BOND_SUPPORTED_ORDER_TYPES = {OrderType.MARKET, OrderType.LIMIT, OrderType.BASKET, OrderType.BULK}


def _resolve_execution_route(instrument):
    venue = (getattr(instrument, "venue", None) or getattr(instrument, "exchange", None) or "MT5").upper()
    if venue in MT5_VENUES:
        return "MT5"
    if india_broker_bridge.supports_instrument(instrument=instrument):
        return "INDIA_BROKER"
    return (venue or "BROKER_HTTP").upper()


def _resolve_execution_bridge(instrument):
    route = _resolve_execution_route(instrument)
    if route == "MT5":
        return route, mt5_bridge
    if route == "INDIA_BROKER":
        return route, india_broker_bridge
    return route, broker_bridge


def _normalize_workflow_value(value, default=None):
    normalized = str(value or default or "").strip().upper()
    return normalized or None


def _normalize_india_validity(value):
    normalized = _normalize_workflow_value(value, "DAY")
    if normalized in {"GTC", "GTD", "DAY"}:
        return "DAY"
    if normalized in {"IOC", "IMMEDIATE_OR_CANCEL"}:
        return "IOC"
    return normalized


def _default_india_product_type(request: OrderPreviewRequest):
    configured_default = (
        (request.instrument.broker_metadata or {}).get("productType")
        or (request.instrument.broker_metadata or {}).get("defaultProductType")
    )
    if configured_default:
        return _normalize_workflow_value(configured_default)
    if request.instrument.asset_class in {AssetClass.FUTURES, AssetClass.OPTIONS, AssetClass.COMMODITIES}:
        return "CARRYFORWARD"
    return "DELIVERY"


def _default_india_variety(request: OrderPreviewRequest):
    if request.order_type in {OrderType.BRACKET, OrderType.COVER}:
        return "ROBO"
    if request.order_type in {OrderType.STOP, OrderType.STOP_LOSS}:
        return "STOPLOSS"
    return _normalize_workflow_value(
        (request.instrument.broker_metadata or {}).get("variety"),
        "NORMAL"
    )


def _resolve_india_workflow(request: OrderPreviewRequest):
    broker_metadata = request.instrument.broker_metadata or {}
    product_type = _normalize_workflow_value(request.product_type, _default_india_product_type(request))
    variety = _normalize_workflow_value(request.variety, _default_india_variety(request))
    validity = _normalize_india_validity(request.time_in_force)
    return {
        "product_type": product_type,
        "variety": variety,
        "validity": validity,
        "instrument_type": _normalize_workflow_value(
            broker_metadata.get("instrumentType") or broker_metadata.get("instrument_type")
        ),
        "exchange": _normalize_workflow_value(request.instrument.exchange or request.instrument.venue),
        "symbol_token": broker_metadata.get("token") or broker_metadata.get("symboltoken") or None,
        "tradingsymbol": broker_metadata.get("symbol") or request.instrument.symbol,
        "lot_size": request.instrument.lot_size or 1.0
    }


def _validate_india_broker_request(request: OrderPreviewRequest):
    broker_metadata = request.instrument.broker_metadata or {}
    workflow = _resolve_india_workflow(request)

    if not workflow["exchange"] or not workflow["tradingsymbol"]:
        raise HTTPException(status_code=400, detail="India broker routing requires exchange and tradingsymbol metadata")

    if not workflow["symbol_token"]:
        raise HTTPException(status_code=400, detail=f"{request.instrument.symbol} is missing broker symbol token metadata")

    allowed_product_types = {
        _normalize_workflow_value(item)
        for item in (broker_metadata.get("productTypes") or broker_metadata.get("product_types") or [])
    }
    if not allowed_product_types:
        allowed_product_types = INDIA_SUPPORTED_PRODUCT_TYPES.get(request.instrument.asset_class, {"DELIVERY", "INTRADAY"})

    if workflow["product_type"] not in allowed_product_types:
        raise HTTPException(
            status_code=400,
            detail=f"{workflow['product_type']} is not enabled for {request.instrument.asset_class.value} on the configured India broker route"
        )

    allowed_varieties = {
        _normalize_workflow_value(item)
        for item in (broker_metadata.get("varietyOptions") or broker_metadata.get("variety_options") or [])
    } or INDIA_SUPPORTED_VARIETIES
    if workflow["variety"] not in allowed_varieties:
        raise HTTPException(status_code=400, detail=f"{workflow['variety']} is not a supported broker variety")

    allowed_validities = {
        _normalize_workflow_value(item)
        for item in (broker_metadata.get("validityOptions") or broker_metadata.get("validity_options") or [])
    } or INDIA_SUPPORTED_VALIDITIES
    if workflow["validity"] not in allowed_validities:
        raise HTTPException(status_code=400, detail=f"{workflow['validity']} is not supported for this India broker instrument")

    lot_size = float(workflow["lot_size"] or 1.0)
    if lot_size > 1:
        multiple = request.volume / lot_size
        if abs(multiple - round(multiple)) > 1e-9:
            raise HTTPException(
                status_code=400,
                detail=f"Quantity must be a whole multiple of lot size {int(lot_size) if lot_size.is_integer() else lot_size}"
            )

    if request.order_type in {OrderType.STOP, OrderType.STOP_LOSS} and request.trigger_price is None:
        raise HTTPException(status_code=400, detail="India broker stop workflows require a trigger price")

    return workflow


def _normalize_supported_types(request: OrderPreviewRequest):
    configured = {
        item.upper()
        for item in (request.instrument.supported_order_types or [])
    }
    if configured:
        return configured
    return DEFAULT_ORDER_TYPES.get(request.instrument.asset_class, {"MARKET"})


def _validate_asset_class_rules(request: OrderPreviewRequest):
    asset_class = request.instrument.asset_class

    if asset_class == AssetClass.MUTUAL_FUNDS:
        if request.order_type not in MUTUAL_FUND_SUPPORTED_ORDER_TYPES:
            raise HTTPException(
                status_code=400,
                detail="MUTUAL_FUNDS currently supports only MARKET, BASKET, and BULK workflows"
            )
        if request.direction != OrderDirection.BUY:
            raise HTTPException(status_code=400, detail="MUTUAL_FUNDS currently supports BUY workflows only")
        if any(value is not None for value in [request.trigger_price, request.sl, request.tp, request.display_volume, request.end_time]):
            raise HTTPException(
                status_code=400,
                detail="MUTUAL_FUNDS does not support trigger, stop loss, take profit, display quantity, or timed algo fields"
            )
        if _normalize_india_validity(request.time_in_force) != "DAY":
            raise HTTPException(status_code=400, detail="MUTUAL_FUNDS supports DAY validity only")
        if request.product_type and _normalize_workflow_value(request.product_type) != "DELIVERY":
            raise HTTPException(status_code=400, detail="MUTUAL_FUNDS uses DELIVERY product type only")

    if asset_class == AssetClass.BONDS:
        if request.order_type not in BOND_SUPPORTED_ORDER_TYPES:
            raise HTTPException(
                status_code=400,
                detail="BONDS currently supports only MARKET, LIMIT, BASKET, and BULK workflows"
            )
        if any(value is not None for value in [request.trigger_price, request.sl, request.tp, request.display_volume, request.end_time]):
            raise HTTPException(
                status_code=400,
                detail="BONDS does not support trigger, bracket, cover, or timed algo fields in the current broker workflow"
            )
        if request.product_type and _normalize_workflow_value(request.product_type) != "DELIVERY":
            raise HTTPException(status_code=400, detail="BONDS uses DELIVERY product type only")


def _validate_order_request(request: OrderPreviewRequest):
    if request.volume <= 0:
        raise HTTPException(status_code=400, detail="Volume must be greater than 0")

    if request.volume < request.instrument.min_trade_volume or request.volume > request.instrument.max_trade_volume:
        raise HTTPException(
            status_code=400,
            detail=f"Volume must be between {request.instrument.min_trade_volume} and {request.instrument.max_trade_volume}"
        )

    _validate_asset_class_rules(request)

    supported = _normalize_supported_types(request)
    if request.order_type.value not in supported:
        raise HTTPException(status_code=400, detail=f"{request.order_type.value} is not enabled for {request.instrument.asset_class.value}")

    if request.order_type in {OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LOSS, OrderType.GTT} and request.price is None:
        raise HTTPException(status_code=400, detail=f"{request.order_type.value} orders require a price")

    if request.order_type == OrderType.BRACKET and (request.sl is None or request.tp is None):
        raise HTTPException(status_code=400, detail="BRACKET orders require both stop loss and take profit")

    if request.order_type == OrderType.COVER and request.sl is None:
        raise HTTPException(status_code=400, detail="COVER orders require a stop loss")

    if request.order_type == OrderType.ICEBERG and not request.display_volume:
        raise HTTPException(status_code=400, detail="ICEBERG orders require display volume")

    if request.order_type in {OrderType.TWAP, OrderType.VWAP} and not request.end_time:
        raise HTTPException(status_code=400, detail=f"{request.order_type.value} orders require an end time")

    route_target = _resolve_execution_route(request.instrument)
    if route_target == "INDIA_BROKER":
        return _validate_india_broker_request(request)
    return {}


async def preview_order(request: OrderPreviewRequest) -> OrderPreviewResponse:
    broker_workflow = _validate_order_request(request)
    quote = await market_data_service.get_quote(request.instrument)

    if request.direction in {OrderDirection.BUY, OrderDirection.UP}:
        reference_price = request.price or request.trigger_price or quote.ask or quote.last or request.instrument.reference_price
    else:
        reference_price = request.price or request.trigger_price or quote.bid or quote.last or request.instrument.reference_price

    if not reference_price or reference_price <= 0:
        raise HTTPException(status_code=400, detail="A usable market reference price is not available")

    margin_requirement = request.instrument.margin_requirement or 1.0
    max_leverage = request.instrument.max_leverage or 1.0
    lot_size = request.instrument.lot_size or 1.0
    notional_value = reference_price * request.volume * lot_size
    required_margin = notional_value * margin_requirement / max(1.0, max_leverage)

    route_target = _resolve_execution_route(request.instrument)
    state = OrderState.VALIDATED.value
    if request.order_type == OrderType.GTT:
        route_target = "GTT_ENGINE"
        state = OrderState.ACCEPTED.value
    elif request.order_type in ALGO_ORDER_TYPES or request.algo_type.lower() in {"iceberg", "twap", "vwap"}:
        route_target = "ALGO_ENGINE"
        state = OrderState.ACCEPTED.value
    elif request.order_type in PENDING_ORDER_TYPES:
        state = OrderState.ACCEPTED.value

    warnings = []
    if quote.stale:
        warnings.append("Quote is stale; preview used reference pricing.")

    if broker_workflow:
        warnings.append(
            f"Broker workflow: {broker_workflow.get('product_type')} / {broker_workflow.get('variety')} / {broker_workflow.get('validity')}"
        )

    return OrderPreviewResponse(
        order_type=request.order_type.value,
        direction=request.direction.value,
        route_target=route_target,
        state=state,
        required_margin=round(required_margin, 8),
        notional_value=round(notional_value, 8),
        reference_price=round(reference_price, 8),
        quote_snapshot=quote.dict(),
        warnings=warnings,
        broker_workflow=broker_workflow
    )


async def place_order(request: CreateOrderCoreRequest):
    preview = await preview_order(request)

    if request.order_type == OrderType.GTT:
        gtt_id = await gtt_engine.register_gtt_order(SimpleNamespace(
            user_id=request.user_id,
            external_order_id=request.external_order_id,
            symbol=request.instrument.symbol,
            direction=request.direction.value.lower(),
            volume=request.volume,
            price=request.price,
            sl=request.sl,
            tp=request.tp,
            asset_class=request.instrument.asset_class.value
        ))
        return {
            "status": "accepted",
            "state": OrderState.ACCEPTED.value,
            "route_target": "GTT_ENGINE",
            "gtt_id": gtt_id,
            "preview": preview.dict()
        }

    algo_type = request.algo_type.lower() if request.algo_type else "none"
    if request.order_type in ALGO_ORDER_TYPES:
        algo_type = request.order_type.value.lower()

    if algo_type in {"iceberg", "twap", "vwap"}:
        algo_id = await algo_engine.start_new_algo(SimpleNamespace(
            user_id=request.user_id,
            symbol=request.instrument.symbol,
            order_type=request.order_type.value.lower(),
            direction=request.direction.value.lower(),
            volume=request.volume,
            price=request.price,
            algo_type=algo_type,
            display_volume=request.display_volume,
            end_time=request.end_time
        ))
        return {
            "status": "accepted",
            "state": OrderState.ACCEPTED.value,
            "route_target": "ALGO_ENGINE",
            "algo_id": algo_id,
            "preview": preview.dict()
        }

    routed_order_type = request.order_type.value.lower()
    if request.order_type in {OrderType.BRACKET, OrderType.COVER}:
        routed_order_type = "market"
    elif request.order_type == OrderType.STOP_LOSS:
        routed_order_type = "stop"

    route_target, bridge = _resolve_execution_bridge(request.instrument)
    bridge_kwargs = {
        "symbol": request.instrument.symbol,
        "order_type": routed_order_type,
        "direction": request.direction.value.lower(),
        "volume": request.volume,
        "price": request.price,
        "sl": request.sl,
        "tp": request.tp,
        "user_id": request.user_id,
        "asset_class": request.instrument.asset_class.value,
        "external_order_id": request.external_order_id,
        "time_in_force": request.time_in_force,
        "product_type": request.product_type,
        "variety": request.variety,
        "display_volume": request.display_volume
    }
    if route_target != "MT5":
        bridge_kwargs["exchange"] = request.instrument.exchange
        bridge_kwargs["venue"] = request.instrument.venue
        bridge_kwargs["broker_metadata"] = request.instrument.broker_metadata

    result = await bridge.place_order(**bridge_kwargs)

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Execution bridge rejected order"))

    state = OrderState.ROUTED.value
    if request.order_type in PENDING_ORDER_TYPES:
        state = OrderState.ACCEPTED.value

    return {
        "status": result.get("status", "accepted"),
        "state": state,
        "ticket": result.get("ticket"),
        "broker_order_id": result.get("broker_order_id"),
        "route_target": route_target,
        "preview": preview.dict(),
        "mock": result.get("mock", False)
    }


async def cancel_order(ticket: int, order_type: str, venue: str = "MT5", broker_order_id: str = None):
    if not ticket and not broker_order_id:
        return {
            "status": "cancelled",
            "state": OrderState.CANCELLED.value
        }

    route_target = (venue or "MT5").upper()
    if route_target in MT5_VENUES:
        result = await mt5_bridge.cancel_order(ticket=ticket, order_type=order_type or "market")
    elif route_target == "INDIA_BROKER":
        result = await india_broker_bridge.cancel_order(
            ticket=ticket,
            broker_order_id=broker_order_id,
            order_type=order_type or "market",
            venue=venue
        )
    else:
        result = await broker_bridge.cancel_order(
            ticket=ticket,
            broker_order_id=broker_order_id,
            order_type=order_type or "market"
        )
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Cancel rejected"))

    return {
        "status": result.get("status", "cancelled"),
        "state": OrderState.CANCELLED.value,
        "ticket": ticket,
        "broker_order_id": result.get("broker_order_id"),
        "mock": result.get("mock", False)
    }


async def amend_order(request: AmendOrderCoreRequest):
    preview = await preview_order(request)
    route_target, bridge = _resolve_execution_bridge(request.instrument)

    routed_order_type = request.order_type.value.lower()
    if request.order_type == OrderType.STOP_LOSS:
        routed_order_type = "stop"

    if route_target == "MT5":
        result = await mt5_bridge.amend_order(
            ticket=request.ticket,
            order_type=routed_order_type,
            price=request.price,
            sl=request.sl,
            tp=request.tp,
            volume=request.volume
        )
    elif route_target == "INDIA_BROKER":
        result = await india_broker_bridge.amend_order(
            ticket=request.ticket,
            broker_order_id=request.broker_order_id,
            symbol=request.instrument.symbol,
            exchange=request.instrument.exchange,
            order_type=routed_order_type,
            direction=request.direction.value.lower(),
            volume=request.volume,
            price=request.price,
            trigger_price=request.trigger_price,
            sl=request.sl,
            tp=request.tp,
            user_id=request.user_id,
            asset_class=request.instrument.asset_class.value,
            external_order_id=request.external_order_id,
            venue=request.instrument.venue,
            broker_metadata=request.instrument.broker_metadata,
            time_in_force=request.time_in_force,
            product_type=request.product_type,
            variety=request.variety,
            display_volume=request.display_volume
        )
    else:
        result = await broker_bridge.amend_order(
            ticket=request.ticket,
            broker_order_id=request.broker_order_id,
            symbol=request.instrument.symbol,
            exchange=request.instrument.exchange,
            order_type=routed_order_type,
            direction=request.direction.value.lower(),
            volume=request.volume,
            price=request.price,
            trigger_price=request.trigger_price,
            sl=request.sl,
            tp=request.tp,
            user_id=request.user_id,
            asset_class=request.instrument.asset_class.value,
            external_order_id=request.external_order_id,
            venue=request.instrument.venue,
            broker_metadata=request.instrument.broker_metadata,
            time_in_force=request.time_in_force,
            product_type=request.product_type,
            variety=request.variety,
            display_volume=request.display_volume
        )

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Amend rejected"))

    return {
        "status": result.get("status", "amended"),
        "state": request.current_state or OrderState.ACCEPTED.value,
        "ticket": result.get("ticket") or request.ticket,
        "broker_order_id": result.get("broker_order_id") or request.broker_order_id,
        "route_target": route_target,
        "preview": preview.dict(),
        "mock": result.get("mock", False)
    }


async def fetch_broker_orders(venue: str = None, exchange: str = None, symbol: str = None):
    instrument = SimpleNamespace(venue=venue, exchange=exchange)
    route_target, bridge = _resolve_execution_bridge(instrument)

    if route_target == "MT5":
        return {
            "status": "unavailable",
            "route_target": route_target,
            "provider": "MT5",
            "orders": [],
            "mock": False
        }

    result = await bridge.fetch_orders(
        venue=venue,
        exchange=exchange,
        symbols=[symbol] if symbol else None
    )

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Broker order-book fetch failed"))

    return {
        "status": result.get("status", "success"),
        "route_target": route_target,
        "provider": result.get("provider") or route_target,
        "orders": result.get("orders", []),
        "mock": result.get("mock", False)
    }


async def fetch_broker_trades(venue: str = None, exchange: str = None, symbol: str = None):
    instrument = SimpleNamespace(venue=venue, exchange=exchange)
    route_target, bridge = _resolve_execution_bridge(instrument)

    if route_target == "MT5":
        return {
            "status": "unavailable",
            "route_target": route_target,
            "provider": "MT5",
            "trades": [],
            "mock": False
        }

    result = await bridge.fetch_trades(
        venue=venue,
        exchange=exchange,
        symbols=[symbol] if symbol else None
    )

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Broker trade-book fetch failed"))

    return {
        "status": result.get("status", "success"),
        "route_target": route_target,
        "provider": result.get("provider") or route_target,
        "trades": result.get("trades", []),
        "mock": result.get("mock", False)
    }


async def fetch_broker_positions(venue: str = None, exchange: str = None, symbol: str = None):
    instrument = SimpleNamespace(venue=venue, exchange=exchange)
    route_target, bridge = _resolve_execution_bridge(instrument)

    if route_target == "MT5":
        return {
            "status": "unavailable",
            "route_target": route_target,
            "provider": "MT5",
            "positions": [],
            "mock": False
        }

    result = await bridge.fetch_positions(
        venue=venue,
        exchange=exchange,
        symbols=[symbol] if symbol else None
    )

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Broker positions fetch failed"))

    return {
        "status": result.get("status", "success"),
        "route_target": route_target,
        "provider": result.get("provider") or route_target,
        "positions": result.get("positions", []),
        "mock": result.get("mock", False)
    }


async def fetch_broker_holdings(venue: str = None, exchange: str = None, symbol: str = None):
    instrument = SimpleNamespace(venue=venue, exchange=exchange)
    route_target, bridge = _resolve_execution_bridge(instrument)

    if route_target == "MT5":
        return {
            "status": "unavailable",
            "route_target": route_target,
            "provider": "MT5",
            "holdings": [],
            "mock": False
        }

    result = await bridge.fetch_holdings(
        venue=venue,
        exchange=exchange,
        symbols=[symbol] if symbol else None
    )

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Broker holdings fetch failed"))

    return {
        "status": result.get("status", "success"),
        "route_target": route_target,
        "provider": result.get("provider") or route_target,
        "holdings": result.get("holdings", []),
        "mock": result.get("mock", False)
    }


async def fetch_broker_instrument_master(venue: str = None, exchange: str = None):
    instrument = SimpleNamespace(venue=venue, exchange=exchange)
    route_target, bridge = _resolve_execution_bridge(instrument)

    if route_target == "MT5":
        return {
            "status": "unavailable",
            "route_target": route_target,
            "provider": "MT5",
            "instruments": [],
            "mock": False
        }

    result = await bridge.fetch_instrument_master(venue=venue, exchange=exchange)

    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("message", "Broker instrument master fetch failed"))

    return {
        "status": result.get("status", "success"),
        "route_target": route_target,
        "provider": result.get("provider") or route_target,
        "instruments": result.get("instruments", []),
        "mock": result.get("mock", False)
    }
