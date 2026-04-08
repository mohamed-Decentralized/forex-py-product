import asyncio
import hashlib
import time
from datetime import datetime, timezone

import requests

from core.config import settings
from core.provider_logging import log_provider_error
from schemas.trading import BarSnapshot, InstrumentPayload, QuoteSnapshot
from services.bridge_instance import mt5_bridge


def _utc_now():
    return datetime.now(timezone.utc)


def _to_float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_price(payload, candidates):
    if not isinstance(payload, dict):
        return None
    for candidate in candidates:
        value = payload.get(candidate)
        parsed = _to_float(value)
        if parsed is not None:
            return parsed
    return None


def _extract_payload(payload):
    if isinstance(payload, list):
        return payload[0] if payload else {}
    if not isinstance(payload, dict):
        return {}

    for key in ("data", "quote", "result", "payload"):
        nested = payload.get(key)
        if isinstance(nested, list):
            return nested[0] if nested else {}
        if isinstance(nested, dict):
            return nested

    return payload


def _extract_history_rows(payload):
    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    if all(isinstance(payload.get(key), list) for key in ("t", "o", "h", "l", "c")):
        timestamps = payload.get("t", [])
        opens = payload.get("o", [])
        highs = payload.get("h", [])
        lows = payload.get("l", [])
        closes = payload.get("c", [])
        volumes = payload.get("v", [])
        rows = []
        for index, timestamp in enumerate(timestamps):
            rows.append({
                "time": timestamp,
                "open": opens[index] if index < len(opens) else None,
                "high": highs[index] if index < len(highs) else None,
                "low": lows[index] if index < len(lows) else None,
                "close": closes[index] if index < len(closes) else None,
                "volume": volumes[index] if index < len(volumes) else None
            })
        return rows

    for key in ("bars", "candles", "history", "data", "result", "payload"):
        nested = payload.get(key)
        if isinstance(nested, list):
            return nested
        if isinstance(nested, dict):
            nested_rows = _extract_history_rows(nested)
            if nested_rows:
                return nested_rows

    return []


def _extract_timestamp(payload):
    if not isinstance(payload, dict):
        return _utc_now()

    for candidate in ("as_of", "timestamp", "updatedAt", "lastUpdated", "time"):
        raw_value = payload.get(candidate)
        if not raw_value:
            continue
        if isinstance(raw_value, datetime):
            return raw_value if raw_value.tzinfo else raw_value.replace(tzinfo=timezone.utc)
        if isinstance(raw_value, (int, float)):
            try:
                return datetime.fromtimestamp(raw_value, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                continue
        if isinstance(raw_value, str):
            try:
                return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
            except ValueError:
                continue

    return _utc_now()


def _parse_bar_timestamp(value):
    if value is None:
        return None

    if isinstance(value, datetime):
        dt_value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return int(dt_value.timestamp() * 1000)

    if isinstance(value, (int, float)):
        numeric = float(value)
        if numeric > 1_000_000_000_000:
            return int(numeric)
        return int(numeric * 1000)

    if isinstance(value, str):
        try:
            return int(float(value)) if "." not in value else _parse_bar_timestamp(float(value))
        except ValueError:
            pass

        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return int(parsed.timestamp() * 1000)
        except ValueError:
            return None

    return None


def _normalize_bar_row(row):
    if isinstance(row, (list, tuple)) and len(row) >= 5:
        bar_time = _parse_bar_timestamp(row[0])
        open_price = _to_float(row[1])
        high_price = _to_float(row[2])
        low_price = _to_float(row[3])
        close_price = _to_float(row[4])
        volume = _to_float(row[5]) if len(row) > 5 else 0.0
    elif isinstance(row, dict):
        bar_time = _parse_bar_timestamp(
            row.get("time")
            or row.get("timestamp")
            or row.get("date")
            or row.get("datetime")
            or row.get("t")
        )
        open_price = _extract_price(row, ("open", "o", "openPrice"))
        high_price = _extract_price(row, ("high", "h", "highPrice"))
        low_price = _extract_price(row, ("low", "l", "lowPrice"))
        close_price = _extract_price(row, ("close", "c", "closePrice", "ltp", "price"))
        volume = _extract_price(row, ("volume", "v", "vol"))
    else:
        return None

    if None in {bar_time, open_price, high_price, low_price, close_price}:
        return None

    return BarSnapshot(
        time=int(bar_time),
        open=float(open_price),
        high=float(high_price),
        low=float(low_price),
        close=float(close_price),
        volume=float(volume or 0.0)
    )


def _resolution_to_seconds(resolution):
    normalized = str(resolution or "15").strip().upper()
    if normalized.isdigit():
        return max(int(normalized), 1) * 60
    if normalized.endswith("D"):
        multiplier = int(normalized[:-1] or 1)
        return multiplier * 24 * 60 * 60
    if normalized.endswith("W"):
        multiplier = int(normalized[:-1] or 1)
        return multiplier * 7 * 24 * 60 * 60
    if normalized.endswith("M"):
        multiplier = int(normalized[:-1] or 1)
        return multiplier * 30 * 24 * 60 * 60
    return 15 * 60


def _align_timestamp(timestamp_seconds, step_seconds):
    timestamp = int(timestamp_seconds or 0)
    step = max(int(step_seconds or 1), 1)
    return timestamp - (timestamp % step)


class MT5QuoteProvider:
    async def get_quote(self, instrument: InstrumentPayload):
        quote = await mt5_bridge.get_market_prices(instrument.symbol)
        if not quote:
            return None

        bid = _to_float(quote.get("bid"))
        ask = _to_float(quote.get("ask"))
        last = _to_float(quote.get("last"))
        if last is None and bid is not None and ask is not None:
            last = round((bid + ask) / 2, 8)

        return QuoteSnapshot(
            symbol=instrument.symbol,
            provider="MT5",
            bid=bid,
            ask=ask,
            last=last,
            as_of=_utc_now(),
            stale=False
        )


class HttpQuoteProvider:
    def __init__(self):
        self.base_url = (settings.MARKET_DATA_BASE_URL or "").rstrip("/")
        self.quote_path_template = settings.MARKET_DATA_QUOTE_PATH_TEMPLATE or "/quotes/{symbol}"
        self.history_path_template = settings.MARKET_DATA_HISTORY_PATH_TEMPLATE or "/history/{symbol}"
        self.timeout_seconds = settings.MARKET_DATA_TIMEOUT_SECONDS

    def is_configured(self):
        return bool(self.base_url)

    def _build_request(self, instrument: InstrumentPayload):
        path = self.quote_path_template
        params = {}

        if "{symbol}" in path:
            path = path.replace("{symbol}", instrument.symbol)
        else:
            params["symbol"] = instrument.symbol

        if instrument.exchange:
            params["exchange"] = instrument.exchange
        if instrument.asset_class:
            params["asset_class"] = instrument.asset_class.value

        headers = {
            "Accept": "application/json"
        }

        if settings.MARKET_DATA_API_KEY:
            headers["Authorization"] = f"Bearer {settings.MARKET_DATA_API_KEY}"
            headers["X-API-Key"] = settings.MARKET_DATA_API_KEY
        if settings.MARKET_DATA_API_SECRET:
            headers["X-API-Secret"] = settings.MARKET_DATA_API_SECRET
        if settings.MARKET_DATA_CLIENT_ID:
            headers["X-Client-Id"] = settings.MARKET_DATA_CLIENT_ID
        if settings.MARKET_DATA_TOTP_SECRET:
            headers["X-TOTP-Secret"] = settings.MARKET_DATA_TOTP_SECRET

        return f"{self.base_url}{path}", params, headers

    def _request_quote(self, instrument: InstrumentPayload):
        url, params, headers = self._build_request(instrument)
        response = requests.get(url, params=params, headers=headers, timeout=self.timeout_seconds)
        response.raise_for_status()
        payload = _extract_payload(response.json())

        bid = _extract_price(payload, ("bid", "bestBid", "buy", "b"))
        ask = _extract_price(payload, ("ask", "bestAsk", "sell", "a"))
        last = _extract_price(payload, ("last", "ltp", "price", "close", "value"))
        if last is None and bid is not None and ask is not None:
            last = round((bid + ask) / 2, 8)

        if last is None:
            return None

        return QuoteSnapshot(
            symbol=instrument.symbol,
            provider=(settings.MARKET_DATA_PROVIDER or "HTTP").upper(),
            bid=bid,
            ask=ask,
            last=last,
            as_of=_extract_timestamp(payload),
            stale=False
        )

    async def get_quote(self, instrument: InstrumentPayload):
        if not self.is_configured():
            return None
        try:
            return await asyncio.to_thread(self._request_quote, instrument)
        except Exception as error:
            log_provider_error(
                provider=(settings.MARKET_DATA_PROVIDER or "HTTP").upper(),
                route_target="MARKET_DATA_QUOTE",
                venue=str(instrument.exchange or instrument.venue or "MARKET_DATA").upper(),
                status="quote_error",
                request_id=f"{instrument.symbol}:{instrument.exchange or instrument.venue or 'quote'}",
                detail=str(error)
            )
            return None

    def _build_history_request(self, instrument: InstrumentPayload, resolution: str, from_ts: int, to_ts: int, count_back: int):
        path = self.history_path_template
        params = {
            "resolution": resolution,
            "from": int(from_ts or 0),
            "to": int(to_ts or 0),
            "count_back": int(count_back or 0)
        }

        if "{symbol}" in path:
            path = path.replace("{symbol}", instrument.symbol)
        else:
            params["symbol"] = instrument.symbol

        if instrument.exchange:
            params["exchange"] = instrument.exchange
        if instrument.asset_class:
            params["asset_class"] = instrument.asset_class.value

        headers = {
            "Accept": "application/json"
        }

        if settings.MARKET_DATA_API_KEY:
            headers["Authorization"] = f"Bearer {settings.MARKET_DATA_API_KEY}"
            headers["X-API-Key"] = settings.MARKET_DATA_API_KEY
        if settings.MARKET_DATA_API_SECRET:
            headers["X-API-Secret"] = settings.MARKET_DATA_API_SECRET
        if settings.MARKET_DATA_CLIENT_ID:
            headers["X-Client-Id"] = settings.MARKET_DATA_CLIENT_ID
        if settings.MARKET_DATA_TOTP_SECRET:
            headers["X-TOTP-Secret"] = settings.MARKET_DATA_TOTP_SECRET

        return f"{self.base_url}{path}", params, headers

    def _request_history(self, instrument: InstrumentPayload, resolution: str, from_ts: int, to_ts: int, count_back: int):
        url, params, headers = self._build_history_request(instrument, resolution, from_ts, to_ts, count_back)
        response = requests.get(url, params=params, headers=headers, timeout=self.timeout_seconds)
        response.raise_for_status()
        payload = response.json()
        rows = _extract_history_rows(payload)
        bars = [_normalize_bar_row(row) for row in rows]
        normalized = [bar for bar in bars if bar is not None]
        normalized.sort(key=lambda item: item.time)
        return normalized

    async def get_history(self, instrument: InstrumentPayload, resolution: str, from_ts: int, to_ts: int, count_back: int):
        if not self.is_configured():
            return []
        try:
            return await asyncio.to_thread(
                self._request_history,
                instrument,
                resolution,
                from_ts,
                to_ts,
                count_back
            )
        except Exception as error:
            log_provider_error(
                provider=(settings.MARKET_DATA_PROVIDER or "HTTP").upper(),
                route_target="MARKET_DATA_HISTORY",
                venue=str(instrument.exchange or instrument.venue or "MARKET_DATA").upper(),
                status="history_error",
                request_id=f"{instrument.symbol}:{resolution}",
                detail=str(error)
            )
            return []


class MarketDataService:
    def __init__(self):
        self.mt5_provider = MT5QuoteProvider()
        self.http_provider = HttpQuoteProvider()
        self.cache = {}
        self.cache_ttl_seconds = max(settings.MARKET_DATA_CACHE_SECONDS, 1)

    def _cache_key(self, instrument: InstrumentPayload, provider_name: str):
        return f"{provider_name}:{instrument.symbol}:{instrument.exchange or ''}"

    def _get_cached_quote(self, instrument: InstrumentPayload, provider_name: str, allow_stale: bool = False):
        cache_key = self._cache_key(instrument, provider_name)
        cached_entry = self.cache.get(cache_key)
        if not cached_entry:
            return None

        cached_quote, cached_at = cached_entry
        age = time.monotonic() - cached_at
        if age <= self.cache_ttl_seconds:
            return cached_quote
        if allow_stale:
            return QuoteSnapshot(
                symbol=cached_quote.symbol,
                provider=f"{cached_quote.provider}_CACHED",
                bid=cached_quote.bid,
                ask=cached_quote.ask,
                last=cached_quote.last,
                as_of=cached_quote.as_of,
                stale=True
            )
        return None

    def _store_cached_quote(self, instrument: InstrumentPayload, provider_name: str, quote: QuoteSnapshot):
        self.cache[self._cache_key(instrument, provider_name)] = (quote, time.monotonic())

    def _build_reference_quote(self, instrument: InstrumentPayload, provider_name: str):
        reference_price = instrument.reference_price or 0.0
        usable_reference = reference_price if reference_price > 0 else None
        return QuoteSnapshot(
            symbol=instrument.symbol,
            provider=f"{provider_name}_REFERENCE",
            bid=usable_reference,
            ask=usable_reference,
            last=usable_reference,
            as_of=_utc_now(),
            stale=True
        )

    def _resolve_provider_names(self, instrument: InstrumentPayload):
        primary = (instrument.quote_provider or settings.MARKET_DATA_PROVIDER or instrument.venue or "MT5").upper()
        aliases = {
            "HTTP": "HTTP",
            "REST": "HTTP",
            "BROKER": "HTTP",
            "SMARTAPI": "HTTP",
            "ANGELONE": "HTTP",
            "MT5": "MT5"
        }
        resolved = aliases.get(primary, primary)
        provider_order = [resolved]
        if resolved != "MT5":
            provider_order.append("MT5")
        provider_order.append("REFERENCE")
        return provider_order

    async def _generate_synthetic_history(self, instrument: InstrumentPayload, resolution: str, from_ts: int, to_ts: int, count_back: int):
        step_seconds = _resolution_to_seconds(resolution)
        now_seconds = int(time.time())
        end_seconds = max(int(to_ts or now_seconds), step_seconds)
        start_seconds = int(from_ts or 0)
        if start_seconds <= 0:
            default_bars = max(int(count_back or 300), 150)
            start_seconds = end_seconds - default_bars * step_seconds

        start_seconds = _align_timestamp(start_seconds, step_seconds)
        end_seconds = _align_timestamp(end_seconds, step_seconds)
        if end_seconds <= start_seconds:
            end_seconds = start_seconds + step_seconds * max(int(count_back or 1), 1)

        max_bars = min(max(int(count_back or 500), 1), 1000)
        quote = await self.get_quote(instrument)
        base_price = (
            quote.last
            or quote.bid
            or quote.ask
            or instrument.reference_price
            or 100.0
        )
        tick_size = max(float(instrument.tick_size or 0.01), 0.0001)

        bars = []
        cursor = start_seconds
        previous_close = max(float(base_price), tick_size)

        while cursor <= end_seconds and len(bars) < max_bars:
            seed_value = int(hashlib.sha256(f"{instrument.symbol}:{resolution}:{cursor}".encode("utf-8")).hexdigest()[:8], 16)
            drift_unit = ((seed_value % 2001) - 1000) / 1000
            amplitude = max(previous_close * 0.0025, tick_size * 8, 0.01)
            close_price = max(tick_size, previous_close + drift_unit * amplitude)
            wick = max(abs(drift_unit) * amplitude * 0.75, tick_size * 3)
            high_price = max(previous_close, close_price) + wick
            low_price = max(tick_size, min(previous_close, close_price) - wick)
            volume = float((seed_value % 900) + 100)

            bars.append(
                BarSnapshot(
                    time=cursor * 1000,
                    open=round(previous_close, 8),
                    high=round(high_price, 8),
                    low=round(low_price, 8),
                    close=round(close_price, 8),
                    volume=volume
                )
            )

            previous_close = close_price
            cursor += step_seconds

        return bars

    async def get_history(self, instrument: InstrumentPayload, resolution: str, from_ts: int, to_ts: int, count_back: int = 300):
        provider_names = self._resolve_provider_names(instrument)

        for provider_name in provider_names:
            if provider_name in {"REFERENCE", "MT5"}:
                continue
            history = await self.http_provider.get_history(instrument, resolution, from_ts, to_ts, count_back)
            if history:
                return history

        return await self._generate_synthetic_history(instrument, resolution, from_ts, to_ts, count_back)

    async def get_quote(self, instrument: InstrumentPayload, force_refresh: bool = False) -> QuoteSnapshot:
        provider_names = self._resolve_provider_names(instrument)

        for provider_name in provider_names:
            if provider_name == "REFERENCE":
                continue

            if not force_refresh:
                cached = self._get_cached_quote(instrument, provider_name)
                if cached:
                    return cached

            if provider_name == "MT5":
                quote = await self.mt5_provider.get_quote(instrument)
            else:
                quote = await self.http_provider.get_quote(instrument)

            if quote:
                self._store_cached_quote(instrument, provider_name, quote)
                return quote

        for provider_name in provider_names:
            if provider_name == "REFERENCE":
                continue
            cached = self._get_cached_quote(instrument, provider_name, allow_stale=True)
            if cached:
                return cached

        primary_provider = provider_names[0] if provider_names else "CATALOG"
        return self._build_reference_quote(instrument, primary_provider)

    def get_provider_health(self):
        return {
          "configuredProvider": (settings.MARKET_DATA_PROVIDER or "MT5").upper(),
          "httpProviderConfigured": self.http_provider.is_configured(),
          "historyProviderConfigured": self.http_provider.is_configured() and bool(self.http_provider.history_path_template),
          "cacheSize": len(self.cache),
          "cacheTtlSeconds": self.cache_ttl_seconds
        }


market_data_service = MarketDataService()
