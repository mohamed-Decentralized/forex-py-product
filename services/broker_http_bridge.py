import asyncio
import json
import time
import uuid

import redis
import requests

from core.config import settings
from core.provider_logging import log_provider_error

redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)


def _to_float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_status(status_value):
    normalized = str(status_value or "").strip().lower()
    if normalized in {"success", "ok", "completed", "filled", "executed"}:
        return "success"
    if normalized in {"accepted", "pending", "open", "queued"}:
        return "accepted"
    if normalized in {"cancelled", "canceled"}:
        return "cancelled"
    if normalized in {"amended", "modified", "updated"}:
        return "amended"
    if normalized in {"error", "failed", "rejected"}:
        return "error"
    return normalized or "accepted"


class BrokerHttpBridge:
    def __init__(self):
        self.trade_event_stream_key = settings.TRADE_EVENT_STREAM_KEY
        self.legacy_trade_fill_queue_key = settings.LEGACY_TRADE_FILL_QUEUE_KEY

    def is_configured(self):
        return bool(settings.BROKER_BASE_URL and settings.BROKER_PROVIDER)

    def provider_name(self):
        return str(settings.BROKER_PROVIDER or "BROKER_HTTP").strip().upper() or "BROKER_HTTP"

    def is_mock_execution_allowed(self):
        return bool(settings.ALLOW_MOCK_EXECUTION) and not bool(settings.STRICT_BROKER_MODE)

    def _build_headers(self):
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json"
        }
        if settings.BROKER_API_KEY:
            headers["Authorization"] = f"Bearer {settings.BROKER_API_KEY}"
            headers["X-API-Key"] = settings.BROKER_API_KEY
        if settings.BROKER_API_SECRET:
            headers["X-API-Secret"] = settings.BROKER_API_SECRET
        if settings.BROKER_CLIENT_ID:
            headers["X-Client-Id"] = settings.BROKER_CLIENT_ID
        if settings.BROKER_PIN:
            headers["X-Client-Pin"] = settings.BROKER_PIN
        if settings.BROKER_TOTP_SECRET:
            headers["X-TOTP-Secret"] = settings.BROKER_TOTP_SECRET
        return headers

    def _build_url(self, template, order_identifier=None):
        if template and str(template).startswith(("http://", "https://")):
            path = str(template)
            if "{order_id}" in path:
                path = path.replace("{order_id}", str(order_identifier or ""))
            return path
        base_url = settings.BROKER_BASE_URL.rstrip("/")
        path = template or "/orders"
        if "{order_id}" in path:
            path = path.replace("{order_id}", str(order_identifier or ""))
        return f"{base_url}{path}"

    def _extract_response_payload(self, response):
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if isinstance(payload, dict):
            for key in ("data", "result", "payload", "order"):
                nested = payload.get(key)
                if isinstance(nested, dict):
                    return nested
        return payload if isinstance(payload, dict) else {}

    def _extract_response_list(self, response):
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if isinstance(payload, list):
            return payload

        if isinstance(payload, dict):
            for key in ("data", "result", "payload", "orders", "orderbook"):
                nested = payload.get(key)
                if isinstance(nested, list):
                    return nested
                if isinstance(nested, dict):
                    for list_key in ("orders", "orderbook", "data", "result"):
                        nested_list = nested.get(list_key)
                        if isinstance(nested_list, list):
                            return nested_list
        return []

    def _normalize_orderbook_entry(self, raw_entry):
        broker_order_id = (
            raw_entry.get("broker_order_id")
            or raw_entry.get("order_id")
            or raw_entry.get("orderId")
            or raw_entry.get("id")
        )
        ticket = raw_entry.get("ticket")
        if ticket is None and broker_order_id and str(broker_order_id).isdigit():
            ticket = int(str(broker_order_id))

        return {
            "broker_order_id": str(broker_order_id) if broker_order_id is not None else None,
            "ticket": ticket,
            "status": _normalize_status(
                raw_entry.get("status")
                or raw_entry.get("state")
                or raw_entry.get("order_status")
                or raw_entry.get("orderStatus")
            ),
            "symbol": raw_entry.get("symbol") or raw_entry.get("tradingsymbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("venue") or raw_entry.get("exchange"),
            "direction": str(
                raw_entry.get("direction")
                or raw_entry.get("transactiontype")
                or raw_entry.get("side")
                or ""
            ).upper() or None,
            "quantity": _to_float(
                raw_entry.get("quantity")
                or raw_entry.get("qty")
                or raw_entry.get("volume")
            ),
            "filled_quantity": _to_float(
                raw_entry.get("filled_quantity")
                or raw_entry.get("filledQty")
                or raw_entry.get("filledshares")
            ),
            "price": _to_float(
                raw_entry.get("price")
                or raw_entry.get("average_price")
                or raw_entry.get("avg_price")
                or raw_entry.get("averageprice")
            ),
            "raw": raw_entry
        }

    def _normalize_trade_entry(self, raw_entry):
        broker_order_id = (
            raw_entry.get("broker_order_id")
            or raw_entry.get("order_id")
            or raw_entry.get("orderId")
            or raw_entry.get("orderid")
            or raw_entry.get("id")
        )
        trade_id = (
            raw_entry.get("trade_id")
            or raw_entry.get("tradeId")
            or raw_entry.get("fill_id")
            or raw_entry.get("fillId")
            or broker_order_id
        )
        quantity = _to_float(
            raw_entry.get("filled_quantity")
            or raw_entry.get("filledQty")
            or raw_entry.get("quantity")
            or raw_entry.get("qty")
            or raw_entry.get("volume")
        )
        fill_price = _to_float(
            raw_entry.get("fill_price")
            or raw_entry.get("trade_price")
            or raw_entry.get("average_price")
            or raw_entry.get("avg_price")
            or raw_entry.get("price")
        )
        return {
            "trade_id": str(trade_id) if trade_id is not None else None,
            "broker_order_id": str(broker_order_id) if broker_order_id is not None else None,
            "symbol": raw_entry.get("symbol") or raw_entry.get("tradingsymbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("venue") or raw_entry.get("exchange"),
            "direction": str(raw_entry.get("direction") or raw_entry.get("side") or raw_entry.get("transactiontype") or "").upper() or None,
            "quantity": quantity,
            "fill_price": fill_price,
            "status": _normalize_status(raw_entry.get("status") or raw_entry.get("state") or "filled"),
            "occurred_at": raw_entry.get("occurred_at") or raw_entry.get("exchange_time") or raw_entry.get("timestamp"),
            "raw": raw_entry
        }

    def _normalize_position_entry(self, raw_entry):
        quantity = _to_float(
            raw_entry.get("quantity")
            or raw_entry.get("qty")
            or raw_entry.get("net_quantity")
            or raw_entry.get("netQty")
            or raw_entry.get("netqty")
            or raw_entry.get("volume")
        )
        average_price = _to_float(
            raw_entry.get("average_price")
            or raw_entry.get("avg_price")
            or raw_entry.get("averageprice")
            or raw_entry.get("price")
            or raw_entry.get("buyavgprice")
        )
        return {
            "position_id": str(raw_entry.get("position_id") or raw_entry.get("id") or raw_entry.get("symbol") or raw_entry.get("tradingsymbol")),
            "symbol": raw_entry.get("symbol") or raw_entry.get("tradingsymbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("venue") or raw_entry.get("exchange"),
            "direction": str(raw_entry.get("direction") or raw_entry.get("side") or raw_entry.get("transactiontype") or "").upper() or None,
            "quantity": quantity,
            "average_price": average_price,
            "status": _normalize_status(raw_entry.get("status") or raw_entry.get("state") or "open"),
            "raw": raw_entry
        }

    def _normalize_holding_entry(self, raw_entry):
        quantity = _to_float(
            raw_entry.get("quantity")
            or raw_entry.get("qty")
            or raw_entry.get("holding_quantity")
            or raw_entry.get("holdingQty")
            or raw_entry.get("netqty")
        )
        average_price = _to_float(
            raw_entry.get("average_price")
            or raw_entry.get("avg_price")
            or raw_entry.get("averageprice")
            or raw_entry.get("buyavgprice")
            or raw_entry.get("price")
        )
        return {
            "holding_id": str(raw_entry.get("holding_id") or raw_entry.get("id") or raw_entry.get("symbol") or raw_entry.get("tradingsymbol")),
            "symbol": raw_entry.get("symbol") or raw_entry.get("tradingsymbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("venue") or raw_entry.get("exchange"),
            "quantity": quantity,
            "average_price": average_price,
            "isin": raw_entry.get("isin") or raw_entry.get("ISIN"),
            "status": _normalize_status(raw_entry.get("status") or raw_entry.get("state") or "open"),
            "raw": raw_entry
        }

    def _normalize_instrument_master_entry(self, raw_entry):
        symbol = raw_entry.get("symbol") or raw_entry.get("tradingsymbol") or raw_entry.get("trading_symbol")
        exchange = raw_entry.get("exchange") or raw_entry.get("segment")
        instrument_type = str(raw_entry.get("instrument_type") or raw_entry.get("instrumentType") or "").upper()
        asset_class = (
            raw_entry.get("asset_class")
            or raw_entry.get("assetClass")
            or ("OPTIONS" if instrument_type.startswith("OPT") else "FUTURES" if instrument_type.startswith("FUT") else "STOCKS")
        )
        return {
            "symbol": str(symbol or "").upper() or None,
            "name": raw_entry.get("name") or raw_entry.get("description") or symbol,
            "asset_class": str(asset_class or "").upper() or "STOCKS",
            "exchange": str(exchange or "").upper() or None,
            "venue": str(raw_entry.get("venue") or exchange or "").upper() or None,
            "currency": raw_entry.get("currency") or "INR",
            "tick_size": _to_float(raw_entry.get("tick_size") or raw_entry.get("tickSize") or raw_entry.get("pricestep")) or 0.01,
            "lot_size": _to_float(raw_entry.get("lot_size") or raw_entry.get("lotSize") or raw_entry.get("lotsize")) or 1,
            "min_trade_volume": _to_float(raw_entry.get("min_trade_volume") or raw_entry.get("minTradeVolume")) or 1,
            "max_trade_volume": _to_float(raw_entry.get("max_trade_volume") or raw_entry.get("maxTradeVolume")) or 100000,
            "quote_provider": str(raw_entry.get("quote_provider") or raw_entry.get("quoteProvider") or raw_entry.get("provider") or "BROKER_HTTP").upper(),
            "supported_order_types": raw_entry.get("supported_order_types") or raw_entry.get("supportedOrderTypes") or [],
            "broker_metadata": raw_entry.get("broker_metadata") or raw_entry.get("brokerMetadata") or raw_entry
        }

    def _publish_settlement(self, action, payload):
        try:
            encoded_payload = json.dumps(payload)
            redis_client.xadd(self.trade_event_stream_key, {"payload": encoded_payload})
            redis_client.lpush(self.legacy_trade_fill_queue_key, encoded_payload)
        except Exception as error:
            print("Broker settlement publish error:", error)

    def _normalize_place_result(self, response_payload, order_type, payload, mock=False):
        status = _normalize_status(
            response_payload.get("status")
            or response_payload.get("state")
            or response_payload.get("result")
        )
        broker_order_id = (
            response_payload.get("broker_order_id")
            or response_payload.get("order_id")
            or response_payload.get("orderId")
            or response_payload.get("id")
        )
        ticket = response_payload.get("ticket")
        if ticket is None and broker_order_id and str(broker_order_id).isdigit():
            ticket = int(str(broker_order_id))

        executed_price = _to_float(
            response_payload.get("executed_price")
            or response_payload.get("average_price")
            or response_payload.get("avg_price")
            or response_payload.get("price")
            or payload.get("price")
        )

        event_id = f"trade_evt_{uuid.uuid4().hex}"
        normalized_order_type = (order_type or "market").lower()
        settlement_action = "PENDING_ORDER_ACCEPTED" if normalized_order_type in {"limit", "stop", "stop_loss"} else "OPEN_POSITION"

        if status in {"success", "accepted"}:
            self._publish_settlement(
                settlement_action,
                {
                    "eventId": event_id,
                    "userId": payload.get("user_id", "default_user"),
                    "ticket": ticket,
                    "asset": payload.get("symbol"),
                    "assetClass": payload.get("asset_class", "INTRADAY"),
                    "type": (payload.get("order_type") or "MARKET").upper(),
                    "direction": (payload.get("direction") or "BUY").upper(),
                    "volume": payload.get("volume"),
                    "price": executed_price or payload.get("price") or 0.0,
                    "externalOrderId": payload.get("external_order_id"),
                    "action": settlement_action,
                    "pnl": 0,
                    "occurredAt": int(time.time()),
                    "mock": mock,
                    "brokerOrderId": str(broker_order_id) if broker_order_id is not None else None
                }
            )

        return {
            "status": status,
            "ticket": ticket,
            "broker_order_id": str(broker_order_id) if broker_order_id is not None else None,
            "executed_price": executed_price,
            "message": response_payload.get("message"),
            "mock": mock,
            "event_id": event_id
        }

    def _place_order_sync(self, payload):
        if not self.is_configured():
            if self.is_mock_execution_allowed():
                mock_payload = {
                    "status": "success",
                    "broker_order_id": f"mock_broker_{uuid.uuid4().hex[:10]}",
                    "price": payload.get("price"),
                    "message": "Mock broker execution accepted"
                }
                return self._normalize_place_result(mock_payload, payload.get("order_type"), payload, mock=True)
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        response = requests.post(
            self._build_url(settings.BROKER_ORDER_PATH),
            headers=self._build_headers(),
            json=payload,
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        return self._normalize_place_result(
            self._extract_response_payload(response),
            payload.get("order_type"),
            payload,
            mock=False
        )

    async def place_order(self, **payload):
        try:
            return await asyncio.to_thread(self._place_order_sync, payload)
        except Exception as error:
            request_id = str(payload.get("external_order_id") or payload.get("symbol") or uuid.uuid4().hex[:12])
            route_target = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), route_target, route_target, "place_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _cancel_order_sync(self, broker_order_id=None, ticket=None, **payload):
        order_identifier = broker_order_id or ticket or payload.get("external_order_id")
        if not order_identifier:
            return {"status": "cancelled", "mock": self.is_mock_execution_allowed()}

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {
                    "status": "cancelled",
                    "broker_order_id": str(order_identifier),
                    "ticket": ticket,
                    "mock": True
                }
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        response = requests.post(
            self._build_url(settings.BROKER_CANCEL_PATH, order_identifier),
            headers=self._build_headers(),
            json=payload,
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        response_payload = self._extract_response_payload(response)
        return {
            "status": _normalize_status(response_payload.get("status") or "cancelled"),
            "broker_order_id": str(
                response_payload.get("broker_order_id")
                or response_payload.get("order_id")
                or order_identifier
            ),
            "ticket": ticket,
            "mock": False
        }

    async def cancel_order(self, **payload):
        try:
            return await asyncio.to_thread(self._cancel_order_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("broker_order_id") or payload.get("ticket") or payload.get("external_order_id") or uuid.uuid4().hex[:12])
            route_target = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), route_target, route_target, "cancel_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _amend_order_sync(self, broker_order_id=None, ticket=None, **payload):
        order_identifier = broker_order_id or ticket or payload.get("external_order_id")
        if not order_identifier:
            return {"status": "error", "message": "Order identifier is required for amend", "mock": False}

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {
                    "status": "amended",
                    "broker_order_id": str(order_identifier),
                    "ticket": ticket,
                    "mock": True,
                    "message": "Mock broker amend accepted"
                }
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        response = requests.patch(
            self._build_url(settings.BROKER_AMEND_PATH, order_identifier),
            headers=self._build_headers(),
            json=payload,
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        response_payload = self._extract_response_payload(response)
        return {
            "status": _normalize_status(response_payload.get("status") or "amended"),
            "broker_order_id": str(
                response_payload.get("broker_order_id")
                or response_payload.get("order_id")
                or order_identifier
            ),
            "ticket": ticket,
            "executed_price": _to_float(
                response_payload.get("executed_price")
                or response_payload.get("average_price")
                or response_payload.get("avg_price")
                or payload.get("price")
            ),
            "message": response_payload.get("message") or "Order amend accepted",
            "mock": False
        }

    async def amend_order(self, **payload):
        try:
            return await asyncio.to_thread(self._amend_order_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("broker_order_id") or payload.get("ticket") or payload.get("external_order_id") or uuid.uuid4().hex[:12])
            route_target = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), route_target, route_target, "amend_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _fetch_orders_sync(self, venue=None, exchange=None, symbols=None):
        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {"status": "mock", "orders": [], "mock": True}
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        url = self._build_url(settings.BROKER_ORDERBOOK_PATH)
        response = requests.get(
            url,
            headers=self._build_headers(),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        if response.status_code == 405:
            response = requests.post(
                url,
                headers=self._build_headers(),
                json={},
                timeout=settings.BROKER_TIMEOUT_SECONDS
            )
        response.raise_for_status()
        orders = [self._normalize_orderbook_entry(item) for item in self._extract_response_list(response)]

        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        if normalized_symbols:
            orders = [order for order in orders if str(order.get("symbol") or "").upper() in normalized_symbols]
        if normalized_exchange:
            orders = [order for order in orders if str(order.get("exchange") or "").upper() == normalized_exchange]
        if normalized_venue:
            orders = [order for order in orders if str(order.get("venue") or order.get("exchange") or "").upper() == normalized_venue]

        return {"status": "success", "orders": orders, "mock": False}

    async def fetch_orders(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_orders_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("venue") or payload.get("exchange") or "orders")
            venue = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), "BROKER_ORDERBOOK", venue, "orders_fetch_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _fetch_trades_sync(self, venue=None, exchange=None, symbols=None):
        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {"status": "mock", "trades": [], "mock": True}
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        url = self._build_url(settings.BROKER_TRADEBOOK_PATH)
        response = requests.get(
            url,
            headers=self._build_headers(),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        if response.status_code == 405:
            response = requests.post(
                url,
                headers=self._build_headers(),
                json={},
                timeout=settings.BROKER_TIMEOUT_SECONDS
            )
        response.raise_for_status()

        trades = [self._normalize_trade_entry(item) for item in self._extract_response_list(response)]
        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        if normalized_symbols:
          trades = [trade for trade in trades if str(trade.get("symbol") or "").upper() in normalized_symbols]
        if normalized_exchange:
          trades = [trade for trade in trades if str(trade.get("exchange") or "").upper() == normalized_exchange]
        if normalized_venue:
          trades = [trade for trade in trades if str(trade.get("venue") or trade.get("exchange") or "").upper() == normalized_venue]

        return {"status": "success", "trades": trades, "mock": False}

    async def fetch_trades(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_trades_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("venue") or payload.get("exchange") or "trades")
            venue = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), "BROKER_TRADEBOOK", venue, "trades_fetch_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _fetch_positions_sync(self, venue=None, exchange=None, symbols=None):
        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {"status": "mock", "positions": [], "mock": True}
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        url = self._build_url(settings.BROKER_POSITIONS_PATH)
        response = requests.get(
            url,
            headers=self._build_headers(),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        if response.status_code == 405:
            response = requests.post(
                url,
                headers=self._build_headers(),
                json={},
                timeout=settings.BROKER_TIMEOUT_SECONDS
            )
        response.raise_for_status()

        positions = [self._normalize_position_entry(item) for item in self._extract_response_list(response)]
        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        if normalized_symbols:
          positions = [position for position in positions if str(position.get("symbol") or "").upper() in normalized_symbols]
        if normalized_exchange:
          positions = [position for position in positions if str(position.get("exchange") or "").upper() == normalized_exchange]
        if normalized_venue:
          positions = [position for position in positions if str(position.get("venue") or position.get("exchange") or "").upper() == normalized_venue]

        return {"status": "success", "positions": positions, "mock": False}

    async def fetch_positions(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_positions_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("venue") or payload.get("exchange") or "positions")
            venue = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), "BROKER_POSITIONS", venue, "positions_fetch_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _fetch_holdings_sync(self, venue=None, exchange=None, symbols=None):
        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {"status": "mock", "holdings": [], "mock": True}
            return {
                "status": "error",
                "message": "Broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        url = self._build_url(settings.BROKER_HOLDINGS_PATH)
        response = requests.get(
            url,
            headers=self._build_headers(),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        if response.status_code == 405:
            response = requests.post(
                url,
                headers=self._build_headers(),
                json={},
                timeout=settings.BROKER_TIMEOUT_SECONDS
            )
        response.raise_for_status()

        holdings = [self._normalize_holding_entry(item) for item in self._extract_response_list(response)]
        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        if normalized_symbols:
            holdings = [holding for holding in holdings if str(holding.get("symbol") or "").upper() in normalized_symbols]
        if normalized_exchange:
            holdings = [holding for holding in holdings if str(holding.get("exchange") or "").upper() == normalized_exchange]
        if normalized_venue:
            holdings = [holding for holding in holdings if str(holding.get("venue") or holding.get("exchange") or "").upper() == normalized_venue]

        return {"status": "success", "holdings": holdings, "mock": False}

    async def fetch_holdings(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_holdings_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("venue") or payload.get("exchange") or "holdings")
            venue = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), "BROKER_HOLDINGS", venue, "holdings_fetch_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}

    def _fetch_instrument_master_sync(self, venue=None, exchange=None):
        instrument_master_url = settings.BROKER_INSTRUMENT_MASTER_URL
        if not instrument_master_url:
            return {"status": "unavailable", "instruments": [], "mock": False}

        response = requests.get(
            self._build_url(instrument_master_url),
            headers=self._build_headers(),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        if response.status_code == 405:
            response = requests.post(
                self._build_url(instrument_master_url),
                headers=self._build_headers(),
                json={},
                timeout=settings.BROKER_TIMEOUT_SECONDS
            )
        response.raise_for_status()

        instruments = [self._normalize_instrument_master_entry(item) for item in self._extract_response_list(response)]
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        if normalized_exchange:
            instruments = [instrument for instrument in instruments if str(instrument.get("exchange") or "").upper() == normalized_exchange]
        if normalized_venue:
            instruments = [instrument for instrument in instruments if str(instrument.get("venue") or "").upper() == normalized_venue]

        instruments = [instrument for instrument in instruments if instrument.get("symbol")]
        return {"status": "success", "instruments": instruments, "mock": False}

    async def fetch_instrument_master(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_instrument_master_sync, **payload)
        except Exception as error:
            request_id = str(payload.get("venue") or payload.get("exchange") or "instrument-master")
            venue = str(payload.get("venue") or payload.get("exchange") or "BROKER_HTTP").upper()
            log_provider_error(self.provider_name(), "BROKER_INSTRUMENT_MASTER", venue, "instrument_master_fetch_error", request_id, str(error))
            return {"status": "error", "message": str(error), "mock": False, "request_id": request_id}
