import asyncio
import base64
import hashlib
import hmac
import struct
import time
import uuid

import requests

from core.config import settings
from services.broker_http_bridge import BrokerHttpBridge, _normalize_status, _to_float


INDIA_VENUES = {"NSE", "BSE", "NFO", "MCX", "BSEMF", "NCDEX"}
ANGEL_ONE_PROVIDERS = {"ANGEL_ONE", "ANGELONE", "ANGEL", "SMARTAPI"}
OPEN_STATUSES = {"accepted", "open", "queued", "trigger pending", "pending", "partially_filled"}
FILLED_STATUSES = {"filled", "complete", "completed", "executed", "success"}
CANCELLED_STATUSES = {"cancelled", "canceled"}
REJECTED_STATUSES = {"rejected", "error", "failed"}
VALIDITY_MAP = {
    "DAY": "DAY",
    "GTC": "DAY",
    "GTD": "DAY",
    "IOC": "IOC",
    "IMMEDIATE_OR_CANCEL": "IOC"
}

INDIA_INSTRUMENT_TYPE_TO_ASSET_CLASS = {
    "EQ": "STOCKS",
    "EQUITY": "STOCKS",
    "ETF": "ETFS",
    "FUTIDX": "FUTURES",
    "FUTSTK": "FUTURES",
    "FUTCOM": "FUTURES",
    "OPTIDX": "OPTIONS",
    "OPTSTK": "OPTIONS",
    "OPTCUR": "OPTIONS",
    "MUTUAL_FUND": "MUTUAL_FUNDS",
    "MF": "MUTUAL_FUNDS",
    "BOND": "BONDS",
    "DEBT": "BONDS"
}


def _normalize_india_status(status_value):
    normalized = str(status_value or "").strip().lower()
    if normalized in FILLED_STATUSES:
        return "filled"
    if normalized in CANCELLED_STATUSES:
        return "cancelled"
    if normalized in REJECTED_STATUSES:
        return "rejected"
    if normalized in OPEN_STATUSES:
        return "open"
    if normalized in {"amended", "modified", "updated"}:
        return "amended"
    return normalized or "open"


def _resolve_india_asset_class(raw_entry):
    instrument_type = str(
        raw_entry.get("instrumenttype")
        or raw_entry.get("instrument_type")
        or raw_entry.get("instrumentType")
        or ""
    ).upper()
    if instrument_type in INDIA_INSTRUMENT_TYPE_TO_ASSET_CLASS:
        return INDIA_INSTRUMENT_TYPE_TO_ASSET_CLASS[instrument_type]

    exchange = str(raw_entry.get("exchange") or raw_entry.get("segment") or "").upper()
    if exchange == "BSEMF":
        return "MUTUAL_FUNDS"
    if exchange in {"NFO", "MCX", "NCDEX"}:
        if instrument_type.startswith("OPT"):
            return "OPTIONS"
        return "FUTURES"
    return "STOCKS"


class IndiaBrokerBridge(BrokerHttpBridge):
    def __init__(self):
        super().__init__()
        self._session_token = None
        self._session_expires_at = 0
        self._mock_orders = {}

    def provider_name(self):
        return str(settings.BROKER_PROVIDER or "").strip().upper()

    def supports_instrument(self, instrument=None, venue=None, exchange=None):
        provider = self.provider_name()
        if provider not in ANGEL_ONE_PROVIDERS:
            return False

        normalized_venue = str(
            venue
            or exchange
            or getattr(instrument, "venue", None)
            or getattr(instrument, "exchange", None)
            or ""
        ).upper()
        return normalized_venue in INDIA_VENUES

    def is_configured(self):
        return bool(
            self.provider_name() in ANGEL_ONE_PROVIDERS
            and settings.BROKER_BASE_URL
            and settings.BROKER_API_KEY
            and settings.BROKER_CLIENT_ID
            and settings.BROKER_PIN
        )

    def _pad_base32(self, secret):
        cleaned = str(secret or "").strip().replace(" ", "")
        padding = (-len(cleaned)) % 8
        return f"{cleaned}{'=' * padding}"

    def _generate_totp(self, secret, interval=30, digits=6):
        if not secret:
            return None

        decoded = base64.b32decode(self._pad_base32(secret), casefold=True)
        counter = int(time.time() // interval)
        digest = hmac.new(decoded, struct.pack(">Q", counter), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        code = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
        return str(code % (10 ** digits)).zfill(digits)

    def _build_auth_headers(self):
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-PrivateKey": settings.BROKER_API_KEY,
            "X-SourceID": settings.BROKER_SOURCE_ID or "WEB"
        }
        if settings.BROKER_API_SECRET:
            headers["X-API-Secret"] = settings.BROKER_API_SECRET
        return headers

    def _extract_auth_token(self, payload):
        if not isinstance(payload, dict):
            return None

        candidates = [payload]
        for key in ("data", "result", "payload"):
            nested = payload.get(key)
            if isinstance(nested, dict):
                candidates.append(nested)

        for candidate in candidates:
            for field in ("jwtToken", "jwt_token", "access_token", "token", "accessToken"):
                token = candidate.get(field)
                if token:
                    return token
        return None

    def _ensure_session_sync(self):
        if self._session_token and self._session_expires_at > time.time():
            return self._session_token

        response = requests.post(
            self._build_url(settings.BROKER_AUTH_PATH),
            headers=self._build_auth_headers(),
            json={
                "clientcode": settings.BROKER_CLIENT_ID,
                "clientCode": settings.BROKER_CLIENT_ID,
                "password": settings.BROKER_PIN,
                "pin": settings.BROKER_PIN,
                "totp": self._generate_totp(settings.BROKER_TOTP_SECRET)
            },
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()

        try:
            payload = response.json()
        except ValueError:
            payload = {}

        token = self._extract_auth_token(payload)
        if not token:
            raise RuntimeError("India broker authentication did not return a usable session token")

        self._session_token = token
        self._session_expires_at = time.time() + max(int(settings.BROKER_SESSION_TTL_SECONDS or 900), 60)
        return self._session_token

    def _build_headers(self):
        headers = self._build_auth_headers()
        headers["Authorization"] = f"Bearer {self._ensure_session_sync()}"
        headers["X-Client-Code"] = settings.BROKER_CLIENT_ID
        return headers

    def _default_product_type(self, asset_class):
        normalized = str(asset_class or "").upper()
        if normalized in {"FUTURES", "OPTIONS", "COMMODITIES"}:
            return "CARRYFORWARD"
        return "DELIVERY"

    def _normalize_validity(self, payload):
        return VALIDITY_MAP.get(str(payload.get("time_in_force") or "DAY").strip().upper(), "DAY")

    def _normalize_variety(self, payload):
        explicit = (payload.get("variety") or (payload.get("broker_metadata") or {}).get("variety"))
        if explicit:
            return str(explicit).strip().upper()
        order_type = str(payload.get("order_type") or "market").lower()
        if order_type in {"stop", "stop_loss"}:
            return "STOPLOSS"
        if order_type in {"bracket", "cover"}:
            return "ROBO"
        return "NORMAL"

    def _resolve_product_type(self, payload):
        explicit = payload.get("product_type") or (payload.get("broker_metadata") or {}).get("productType")
        if explicit:
            return str(explicit).strip().upper()
        return self._default_product_type(payload.get("asset_class"))

    def _normalize_quantity(self, payload):
        broker_metadata = payload.get("broker_metadata") or {}
        lot_size = _to_float(broker_metadata.get("lotSize") or broker_metadata.get("lot_size")) or 1
        volume = _to_float(payload.get("volume")) or 0
        if lot_size > 1:
            if volume < lot_size:
                volume = lot_size
            lots = round(volume / lot_size)
            quantity = int(lots * lot_size)
        else:
            quantity = int(round(volume))
        return max(quantity, 1)

    def _normalize_price(self, value):
        parsed = _to_float(value)
        return round(parsed, 8) if parsed is not None else None

    def _build_order_payload(self, payload, order_identifier=None):
        broker_metadata = payload.get("broker_metadata") or {}
        exchange = str(payload.get("exchange") or payload.get("venue") or broker_metadata.get("segment") or "").upper()
        tradingsymbol = broker_metadata.get("symbol") or payload.get("symbol")
        symboltoken = broker_metadata.get("token") or broker_metadata.get("symboltoken") or tradingsymbol
        if not tradingsymbol:
            raise ValueError("Broker tradingsymbol is required for India broker routing")

        order_type = str(payload.get("order_type") or "market").lower()
        direction = str(payload.get("direction") or "buy").upper()
        product_type = self._resolve_product_type(payload)
        price = self._normalize_price(payload.get("price"))
        trigger_price = self._normalize_price(payload.get("trigger_price"))
        provider_order_type = "MARKET"

        if order_type == "limit":
            provider_order_type = "LIMIT"
        elif order_type in {"stop", "stop_loss"}:
            provider_order_type = "STOPLOSS_LIMIT" if price not in (None, 0) else "STOPLOSS_MARKET"

        request_payload = {
            "variety": self._normalize_variety(payload),
            "tradingsymbol": tradingsymbol,
            "symboltoken": symboltoken,
            "transactiontype": "BUY" if direction in {"BUY", "UP"} else "SELL",
            "exchange": exchange,
            "ordertype": provider_order_type,
            "producttype": product_type,
            "duration": self._normalize_validity(payload),
            "quantity": self._normalize_quantity(payload)
        }

        if order_identifier is not None:
            request_payload["orderid"] = str(order_identifier)

        if provider_order_type == "LIMIT":
            request_payload["price"] = price or 0
        elif provider_order_type == "STOPLOSS_LIMIT":
            request_payload["price"] = price or trigger_price or 0
            request_payload["triggerprice"] = trigger_price or price or 0
        elif provider_order_type == "STOPLOSS_MARKET":
            request_payload["price"] = 0
            request_payload["triggerprice"] = trigger_price or price or 0
        else:
            request_payload["price"] = 0

        if payload.get("sl") is not None:
            request_payload["stoploss"] = self._normalize_price(payload.get("sl")) or 0
        if payload.get("tp") is not None:
            request_payload["squareoff"] = self._normalize_price(payload.get("tp")) or 0
        if payload.get("display_volume") is not None:
            request_payload["disclosedquantity"] = max(int(round(_to_float(payload.get("display_volume")) or 0)), 0)

        return request_payload

    def _normalize_orderbook_entry(self, raw_entry):
        raw_status = (
            raw_entry.get("status")
            or raw_entry.get("orderstatus")
            or raw_entry.get("orderStatus")
            or raw_entry.get("state")
        )
        broker_order_id = (
            raw_entry.get("orderid")
            or raw_entry.get("order_id")
            or raw_entry.get("orderId")
            or raw_entry.get("id")
        )
        avg_price = _to_float(
            raw_entry.get("averageprice")
            or raw_entry.get("average_price")
            or raw_entry.get("avg_price")
            or raw_entry.get("price")
        )
        return {
            "broker_order_id": str(broker_order_id) if broker_order_id is not None else None,
            "ticket": int(str(broker_order_id)) if broker_order_id and str(broker_order_id).isdigit() else None,
            "status": _normalize_india_status(raw_status),
            "symbol": raw_entry.get("tradingsymbol") or raw_entry.get("symbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("exchange"),
            "direction": str(raw_entry.get("transactiontype") or raw_entry.get("side") or "").upper() or None,
            "quantity": _to_float(raw_entry.get("quantity") or raw_entry.get("qty")),
            "filled_quantity": _to_float(
                raw_entry.get("filledshares")
                or raw_entry.get("filled_quantity")
                or raw_entry.get("filledQty")
            ),
            "price": avg_price,
            "raw": raw_entry
        }

    def _normalize_trade_entry(self, raw_entry):
        broker_order_id = (
            raw_entry.get("orderid")
            or raw_entry.get("order_id")
            or raw_entry.get("orderId")
            or raw_entry.get("id")
        )
        trade_id = (
            raw_entry.get("tradeid")
            or raw_entry.get("trade_id")
            or raw_entry.get("tradeId")
            or raw_entry.get("fillid")
            or raw_entry.get("fill_id")
            or broker_order_id
        )
        return {
            "trade_id": str(trade_id) if trade_id is not None else None,
            "broker_order_id": str(broker_order_id) if broker_order_id is not None else None,
            "symbol": raw_entry.get("tradingsymbol") or raw_entry.get("symbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("exchange"),
            "direction": str(raw_entry.get("transactiontype") or raw_entry.get("side") or "").upper() or None,
            "quantity": _to_float(
                raw_entry.get("filledshares")
                or raw_entry.get("filledQty")
                or raw_entry.get("quantity")
                or raw_entry.get("qty")
            ),
            "fill_price": _to_float(
                raw_entry.get("fillprice")
                or raw_entry.get("trade_price")
                or raw_entry.get("averageprice")
                or raw_entry.get("price")
            ),
            "status": _normalize_india_status(raw_entry.get("status") or raw_entry.get("state") or "filled"),
            "occurred_at": raw_entry.get("exchtime") or raw_entry.get("exchange_time") or raw_entry.get("updatetime"),
            "raw": raw_entry
        }

    def _normalize_position_entry(self, raw_entry):
        net_quantity = _to_float(
            raw_entry.get("netqty")
            or raw_entry.get("netQty")
            or raw_entry.get("net_quantity")
            or raw_entry.get("quantity")
            or raw_entry.get("qty")
            or raw_entry.get("sellqty")
            or raw_entry.get("buyqty")
        )
        if net_quantity is None:
            buy_qty = _to_float(raw_entry.get("buyqty")) or 0
            sell_qty = _to_float(raw_entry.get("sellqty")) or 0
            net_quantity = buy_qty - sell_qty

        average_price = _to_float(
            raw_entry.get("averageprice")
            or raw_entry.get("avgnetprice")
            or raw_entry.get("buyavgprice")
            or raw_entry.get("price")
        )
        direction = "SELL" if (net_quantity or 0) < 0 else "BUY"
        return {
            "position_id": str(raw_entry.get("id") or raw_entry.get("tradingsymbol") or raw_entry.get("symbol")),
            "symbol": raw_entry.get("tradingsymbol") or raw_entry.get("symbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("exchange"),
            "direction": direction,
            "quantity": abs(net_quantity or 0),
            "average_price": average_price,
            "status": "open" if abs(net_quantity or 0) > 0 else "closed",
            "raw": raw_entry
        }

    def _normalize_holding_entry(self, raw_entry):
        quantity = _to_float(
            raw_entry.get("quantity")
            or raw_entry.get("qty")
            or raw_entry.get("holdingqty")
            or raw_entry.get("holding_quantity")
            or raw_entry.get("availableqty")
            or raw_entry.get("netqty")
        )
        average_price = _to_float(
            raw_entry.get("averageprice")
            or raw_entry.get("average_price")
            or raw_entry.get("avg_price")
            or raw_entry.get("buyavgprice")
            or raw_entry.get("price")
        )
        return {
            "holding_id": str(raw_entry.get("id") or raw_entry.get("tradingsymbol") or raw_entry.get("symbol")),
            "symbol": raw_entry.get("tradingsymbol") or raw_entry.get("symbol"),
            "exchange": raw_entry.get("exchange"),
            "venue": raw_entry.get("exchange"),
            "quantity": quantity,
            "average_price": average_price,
            "isin": raw_entry.get("isin") or raw_entry.get("ISIN"),
            "status": _normalize_india_status(raw_entry.get("status") or raw_entry.get("state") or "open"),
            "raw": raw_entry
        }

    def _normalize_instrument_master_entry(self, raw_entry):
        symbol = raw_entry.get("tradingsymbol") or raw_entry.get("symbol")
        exchange = str(raw_entry.get("exchange") or raw_entry.get("segment") or "").upper() or None
        instrument_type = str(
            raw_entry.get("instrumenttype")
            or raw_entry.get("instrument_type")
            or raw_entry.get("instrumentType")
            or ""
        ).upper() or None
        lot_size = _to_float(raw_entry.get("lotsize") or raw_entry.get("lot_size") or raw_entry.get("lotSize")) or 1
        tick_size = _to_float(raw_entry.get("tick_size") or raw_entry.get("tickSize") or raw_entry.get("pricestep")) or 0.05
        return {
            "symbol": str(symbol or "").upper() or None,
            "name": raw_entry.get("name") or raw_entry.get("symbolname") or raw_entry.get("description") or symbol,
            "asset_class": _resolve_india_asset_class(raw_entry),
            "exchange": exchange,
            "venue": exchange,
            "currency": raw_entry.get("currency") or "INR",
            "tick_size": tick_size,
            "lot_size": lot_size,
            "min_trade_volume": lot_size,
            "max_trade_volume": _to_float(raw_entry.get("maxqty") or raw_entry.get("maxQty")) or max(lot_size * 1000, lot_size),
            "quote_provider": exchange or self.provider_name(),
            "supported_order_types": raw_entry.get("supported_order_types") or raw_entry.get("supportedOrderTypes") or [],
            "broker_metadata": {
                "symbol": raw_entry.get("tradingsymbol") or raw_entry.get("symbol"),
                "token": raw_entry.get("symboltoken") or raw_entry.get("token") or raw_entry.get("instrument_token"),
                "segment": exchange,
                "productType": self._default_product_type(_resolve_india_asset_class(raw_entry)),
                "productTypes": ["CARRYFORWARD", "INTRADAY"] if _resolve_india_asset_class(raw_entry) in {"FUTURES", "OPTIONS", "COMMODITIES"} else ["DELIVERY", "INTRADAY"] if _resolve_india_asset_class(raw_entry) in {"STOCKS", "ETFS"} else ["DELIVERY"],
                "validityOptions": ["DAY", "IOC"] if exchange in {"NSE", "BSE", "NFO", "MCX", "NCDEX"} else ["DAY"],
                "varietyOptions": ["NORMAL", "STOPLOSS", "AMO", "ROBO"] if _resolve_india_asset_class(raw_entry) in {"FUTURES", "OPTIONS"} else ["NORMAL", "STOPLOSS", "AMO"],
                "instrumentType": instrument_type,
                "expiry": raw_entry.get("expiry"),
                "strike": _to_float(raw_entry.get("strike") or raw_entry.get("strikeprice")),
                "optionType": raw_entry.get("optiontype") or raw_entry.get("option_type"),
                "isin": raw_entry.get("isin") or raw_entry.get("ISIN")
            }
        }

    def _store_mock_order(self, broker_order_id, payload, status="open"):
        broker_payload = self._build_order_payload(payload)
        self._mock_orders[str(broker_order_id)] = {
            "broker_order_id": str(broker_order_id),
            "ticket": int(str(broker_order_id)) if str(broker_order_id).isdigit() else None,
            "status": status,
            "symbol": broker_payload.get("tradingsymbol"),
            "exchange": broker_payload.get("exchange"),
            "venue": broker_payload.get("exchange"),
            "direction": broker_payload.get("transactiontype"),
            "quantity": _to_float(broker_payload.get("quantity")),
            "filled_quantity": 0.0 if status != "filled" else _to_float(broker_payload.get("quantity")),
            "price": self._normalize_price(payload.get("price")) or 0.0,
            "raw": broker_payload
        }

    def _build_mock_trades(self, venue=None, exchange=None, symbols=None):
        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        trades = []
        for order in self._mock_orders.values():
            if str(order.get("status") or "").lower() != "filled":
                continue
            if normalized_symbols and str(order.get("symbol") or "").upper() not in normalized_symbols:
                continue
            if normalized_exchange and str(order.get("exchange") or "").upper() != normalized_exchange:
                continue
            if normalized_venue and str(order.get("venue") or "").upper() != normalized_venue:
                continue
            trades.append({
                "trade_id": f"mock_trade_{order['broker_order_id']}",
                "broker_order_id": order["broker_order_id"],
                "symbol": order.get("symbol"),
                "exchange": order.get("exchange"),
                "venue": order.get("venue"),
                "direction": order.get("direction"),
                "quantity": order.get("quantity"),
                "fill_price": order.get("price"),
                "status": "filled",
                "occurred_at": None,
                "raw": order.get("raw")
            })
        return trades

    def _build_mock_positions(self, venue=None, exchange=None, symbols=None):
        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        grouped = {}
        for order in self._mock_orders.values():
            if str(order.get("status") or "").lower() != "filled":
                continue
            symbol = str(order.get("symbol") or "").upper()
            if normalized_symbols and symbol not in normalized_symbols:
                continue
            if normalized_exchange and str(order.get("exchange") or "").upper() != normalized_exchange:
                continue
            if normalized_venue and str(order.get("venue") or "").upper() != normalized_venue:
                continue
            multiplier = -1 if str(order.get("direction") or "").upper() == "SELL" else 1
            key = (symbol, str(order.get("exchange") or "").upper())
            grouped.setdefault(key, {"quantity": 0.0, "notional": 0.0})
            grouped[key]["quantity"] += multiplier * float(order.get("quantity") or 0)
            grouped[key]["notional"] += multiplier * float(order.get("quantity") or 0) * float(order.get("price") or 0)

        positions = []
        for (symbol, exchange_key), payload in grouped.items():
            quantity = payload["quantity"]
            if abs(quantity) <= 0:
                continue
            average_price = abs(payload["notional"] / quantity) if quantity else 0
            positions.append({
                "position_id": f"mock_position_{symbol}_{exchange_key}",
                "symbol": symbol,
                "exchange": exchange_key,
                "venue": exchange_key,
                "direction": "SELL" if quantity < 0 else "BUY",
                "quantity": abs(quantity),
                "average_price": average_price,
                "status": "open",
                "raw": {
                    "symbol": symbol,
                    "exchange": exchange_key
                }
            })
        return positions

    def _build_mock_holdings(self, venue=None, exchange=None, symbols=None):
        normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
        normalized_exchange = str(exchange or "").upper()
        normalized_venue = str(venue or "").upper()
        grouped = {}
        for order in self._mock_orders.values():
            if str(order.get("status") or "").lower() != "filled":
                continue
            exchange_key = str(order.get("exchange") or "").upper()
            if exchange_key not in {"NSE", "BSE", "BSEMF"}:
                continue
            symbol = str(order.get("symbol") or "").upper()
            if normalized_symbols and symbol not in normalized_symbols:
                continue
            if normalized_exchange and exchange_key != normalized_exchange:
                continue
            if normalized_venue and str(order.get("venue") or "").upper() != normalized_venue:
                continue
            key = (symbol, exchange_key)
            grouped.setdefault(key, {"quantity": 0.0, "notional": 0.0})
            multiplier = -1 if str(order.get("direction") or "").upper() == "SELL" else 1
            grouped[key]["quantity"] += multiplier * float(order.get("quantity") or 0)
            grouped[key]["notional"] += multiplier * float(order.get("quantity") or 0) * float(order.get("price") or 0)

        holdings = []
        for (symbol, exchange_key), payload in grouped.items():
            quantity = payload["quantity"]
            if quantity <= 0:
                continue
            average_price = payload["notional"] / quantity if quantity else 0
            holdings.append({
                "holding_id": f"mock_holding_{symbol}_{exchange_key}",
                "symbol": symbol,
                "exchange": exchange_key,
                "venue": exchange_key,
                "quantity": quantity,
                "average_price": average_price,
                "isin": None,
                "status": "open",
                "raw": {
                    "symbol": symbol,
                    "exchange": exchange_key
                }
            })
        return holdings

    def _place_order_sync(self, payload):
        if not self.supports_instrument(venue=payload.get("venue"), exchange=payload.get("exchange")):
            return super()._place_order_sync(payload)

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                broker_order_id = f"mock_india_{uuid.uuid4().hex[:10]}"
                self._store_mock_order(broker_order_id, payload, status="open")
                return self._normalize_place_result(
                    {
                        "status": "accepted",
                        "broker_order_id": broker_order_id,
                        "price": payload.get("price"),
                        "message": "Mock India broker execution accepted"
                    },
                    payload.get("order_type"),
                    payload,
                    mock=True
                )
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        mapped_payload = self._build_order_payload(payload)
        response = requests.post(
            self._build_url(settings.BROKER_ORDER_PATH),
            headers=self._build_headers(),
            json=mapped_payload,
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        response_payload = self._extract_response_payload(response)
        if "orderid" in response_payload and "order_id" not in response_payload:
            response_payload["order_id"] = response_payload.get("orderid")
        return self._normalize_place_result(response_payload, payload.get("order_type"), payload, mock=False)

    def _cancel_order_sync(self, broker_order_id=None, ticket=None, **payload):
        order_identifier = broker_order_id or ticket or payload.get("external_order_id")
        if not self.supports_instrument(venue=payload.get("venue"), exchange=payload.get("exchange")):
            return super()._cancel_order_sync(broker_order_id=broker_order_id, ticket=ticket, **payload)

        if not order_identifier:
            return {"status": "cancelled", "mock": self.is_mock_execution_allowed()}

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                if str(order_identifier) in self._mock_orders:
                    self._mock_orders[str(order_identifier)]["status"] = "cancelled"
                return {
                    "status": "cancelled",
                    "broker_order_id": str(order_identifier),
                    "ticket": ticket,
                    "mock": True
                }
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        response = requests.post(
            self._build_url(settings.BROKER_CANCEL_PATH, order_identifier),
            headers=self._build_headers(),
            json={
                "variety": (payload.get("broker_metadata") or {}).get("variety") or "NORMAL",
                "orderid": str(order_identifier)
            },
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        response_payload = self._extract_response_payload(response)
        return {
            "status": _normalize_status(response_payload.get("status") or "cancelled"),
            "broker_order_id": str(response_payload.get("orderid") or response_payload.get("order_id") or order_identifier),
            "ticket": ticket,
            "mock": False
        }

    def _amend_order_sync(self, broker_order_id=None, ticket=None, **payload):
        order_identifier = broker_order_id or ticket or payload.get("external_order_id")
        if not self.supports_instrument(venue=payload.get("venue"), exchange=payload.get("exchange")):
            return super()._amend_order_sync(broker_order_id=broker_order_id, ticket=ticket, **payload)

        if not order_identifier:
            return {"status": "error", "message": "Order identifier is required for amend", "mock": False}

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                if str(order_identifier) in self._mock_orders:
                    self._store_mock_order(order_identifier, payload, status="open")
                return {
                    "status": "amended",
                    "broker_order_id": str(order_identifier),
                    "ticket": ticket,
                    "mock": True,
                    "message": "Mock India broker amend accepted"
                }
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        response = requests.post(
            self._build_url(settings.BROKER_AMEND_PATH, order_identifier),
            headers=self._build_headers(),
            json=self._build_order_payload(payload, order_identifier=order_identifier),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        response_payload = self._extract_response_payload(response)
        return {
            "status": _normalize_status(response_payload.get("status") or "amended"),
            "broker_order_id": str(response_payload.get("orderid") or response_payload.get("order_id") or order_identifier),
            "ticket": ticket,
            "executed_price": _to_float(
                response_payload.get("averageprice")
                or response_payload.get("average_price")
                or response_payload.get("avg_price")
                or payload.get("price")
            ),
            "message": response_payload.get("message") or "Order amend accepted",
            "mock": False
        }

    def _fetch_orders_sync(self, venue=None, exchange=None, symbols=None):
        if not self.supports_instrument(venue=venue, exchange=exchange):
            return super()._fetch_orders_sync(venue=venue, exchange=exchange, symbols=symbols)

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                orders = list(self._mock_orders.values())
                normalized_symbols = {str(symbol).upper() for symbol in (symbols or []) if symbol}
                normalized_exchange = str(exchange or "").upper()
                normalized_venue = str(venue or "").upper()
                if normalized_symbols:
                    orders = [order for order in orders if str(order.get("symbol") or "").upper() in normalized_symbols]
                if normalized_exchange:
                    orders = [order for order in orders if str(order.get("exchange") or "").upper() == normalized_exchange]
                if normalized_venue:
                    orders = [order for order in orders if str(order.get("venue") or "").upper() == normalized_venue]
                return {"status": "mock", "orders": orders, "mock": True, "provider": self.provider_name()}
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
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
            orders = [order for order in orders if str(order.get("venue") or "").upper() == normalized_venue]

        return {
            "status": "success",
            "orders": orders,
            "mock": False,
            "provider": self.provider_name()
        }

    async def fetch_orders(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_orders_sync, **payload)
        except Exception as error:
            return {"status": "error", "message": str(error), "mock": False}

    def _fetch_trades_sync(self, venue=None, exchange=None, symbols=None):
        if not self.supports_instrument(venue=venue, exchange=exchange):
            return super()._fetch_trades_sync(venue=venue, exchange=exchange, symbols=symbols)

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {
                    "status": "mock",
                    "trades": self._build_mock_trades(venue=venue, exchange=exchange, symbols=symbols),
                    "mock": True,
                    "provider": self.provider_name()
                }
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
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
            trades = [trade for trade in trades if str(trade.get("venue") or "").upper() == normalized_venue]

        return {"status": "success", "trades": trades, "mock": False, "provider": self.provider_name()}

    async def fetch_trades(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_trades_sync, **payload)
        except Exception as error:
            return {"status": "error", "message": str(error), "mock": False}

    def _fetch_positions_sync(self, venue=None, exchange=None, symbols=None):
        if not self.supports_instrument(venue=venue, exchange=exchange):
            return super()._fetch_positions_sync(venue=venue, exchange=exchange, symbols=symbols)

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {
                    "status": "mock",
                    "positions": self._build_mock_positions(venue=venue, exchange=exchange, symbols=symbols),
                    "mock": True,
                    "provider": self.provider_name()
                }
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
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
            positions = [position for position in positions if str(position.get("venue") or "").upper() == normalized_venue]

        return {"status": "success", "positions": positions, "mock": False, "provider": self.provider_name()}

    async def fetch_positions(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_positions_sync, **payload)
        except Exception as error:
            return {"status": "error", "message": str(error), "mock": False}

    def _fetch_holdings_sync(self, venue=None, exchange=None, symbols=None):
        if not self.supports_instrument(venue=venue, exchange=exchange):
            return super()._fetch_holdings_sync(venue=venue, exchange=exchange, symbols=symbols)

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {
                    "status": "mock",
                    "holdings": self._build_mock_holdings(venue=venue, exchange=exchange, symbols=symbols),
                    "mock": True,
                    "provider": self.provider_name()
                }
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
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
            holdings = [holding for holding in holdings if str(holding.get("venue") or "").upper() == normalized_venue]

        return {"status": "success", "holdings": holdings, "mock": False, "provider": self.provider_name()}

    async def fetch_holdings(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_holdings_sync, **payload)
        except Exception as error:
            return {"status": "error", "message": str(error), "mock": False}

    def _fetch_instrument_master_sync(self, venue=None, exchange=None):
        if not settings.BROKER_INSTRUMENT_MASTER_URL:
            if self.is_mock_execution_allowed():
                return {"status": "mock", "instruments": [], "mock": True, "provider": self.provider_name()}
            return {"status": "unavailable", "instruments": [], "mock": False, "provider": self.provider_name()}

        if not self.is_configured():
            if self.is_mock_execution_allowed():
                return {"status": "mock", "instruments": [], "mock": True, "provider": self.provider_name()}
            return {
                "status": "error",
                "message": "India broker bridge is not configured and mock execution is disabled",
                "mock": False
            }

        response = requests.get(
            self._build_url(settings.BROKER_INSTRUMENT_MASTER_URL),
            headers=self._build_headers(),
            timeout=settings.BROKER_TIMEOUT_SECONDS
        )
        if response.status_code == 405:
            response = requests.post(
                self._build_url(settings.BROKER_INSTRUMENT_MASTER_URL),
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
        return {"status": "success", "instruments": instruments, "mock": False, "provider": self.provider_name()}

    async def fetch_instrument_master(self, **payload):
        try:
            return await asyncio.to_thread(self._fetch_instrument_master_sync, **payload)
        except Exception as error:
            return {"status": "error", "message": str(error), "mock": False}
