import threading
import queue
import time
import platform
import asyncio
import json
import uuid
import redis
from core.config import settings

redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)

class MT5Engine(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.is_windows = platform.system() == 'Windows'
        self.connected = False
        self.mt5 = None
        self.req_queue = queue.Queue()
        self.trade_event_stream_key = settings.TRADE_EVENT_STREAM_KEY
        self.legacy_trade_fill_queue_key = settings.LEGACY_TRADE_FILL_QUEUE_KEY

    def run(self):
        # Initialize MT5 here exclusively in the dedicated thread
        if self.is_windows:
            try:
                import MetaTrader5 as mt5
                self.mt5 = mt5
                self.connected = self._initialize_terminal()
            except Exception as error:
                self.connected = False
                print(f"MT5 import/initialization failed: {error}")
        else:
            self.connected = False

        while True:
            try:
                task = self.req_queue.get(timeout=1.0)
                action, kwargs, future, loop = task
                
                try:
                    result = self._execute(action, **kwargs)
                    loop.call_soon_threadsafe(future.set_result, result)
                except Exception as e:
                    loop.call_soon_threadsafe(future.set_exception, e)
                finally:
                    self.req_queue.task_done()
                    
            except queue.Empty:
                pass

    def is_mock_execution_allowed(self):
        return bool(settings.ALLOW_MOCK_EXECUTION) and not bool(settings.STRICT_BROKER_MODE)

    def _initialize_terminal(self):
        timeout_ms = int(getattr(settings, "MT5_TIMEOUT_MS", 60000) or 60000)
        portable_mode = bool(getattr(settings, "MT5_PORTABLE_MODE", False))
        terminal_path = str(getattr(settings, "MT5_TERMINAL_PATH", "") or "").strip()

        initialize_kwargs = {}
        if settings.MT5_LOGIN:
            initialize_kwargs["login"] = int(settings.MT5_LOGIN)
        if settings.MT5_PASSWORD:
            initialize_kwargs["password"] = settings.MT5_PASSWORD
        if settings.MT5_SERVER:
            initialize_kwargs["server"] = settings.MT5_SERVER
        if timeout_ms:
            initialize_kwargs["timeout"] = timeout_ms
        if portable_mode:
            initialize_kwargs["portable"] = True

        initialized = (
            self.mt5.initialize(terminal_path, **initialize_kwargs)
            if terminal_path
            else self.mt5.initialize(**initialize_kwargs)
        )

        if not initialized:
            print(f"MT5 initialize failed: {self.mt5.last_error()}")
            return False

        target_login = int(settings.MT5_LOGIN or 0)
        target_server = (settings.MT5_SERVER or "").strip()
        if target_login > 0:
            account_info = self.mt5.account_info()
            current_login = int(getattr(account_info, "login", 0) or 0) if account_info else 0
            current_server = str(getattr(account_info, "server", "") or "").strip() if account_info else ""
            server_matches = not target_server or current_server.lower() == target_server.lower()

            if current_login != target_login or not server_matches:
                login_kwargs = {}
                if settings.MT5_PASSWORD:
                    login_kwargs["password"] = settings.MT5_PASSWORD
                if target_server:
                    login_kwargs["server"] = target_server
                if timeout_ms:
                    login_kwargs["timeout"] = timeout_ms

                if not self.mt5.login(target_login, **login_kwargs):
                    print(f"MT5 login failed for account {target_login}: {self.mt5.last_error()}")
                    self.mt5.shutdown()
                    return False

        account_info = self.mt5.account_info()
        if account_info:
            print(
                "MT5 connected:",
                {
                    "login": getattr(account_info, "login", None),
                    "server": getattr(account_info, "server", None),
                    "company": getattr(account_info, "company", None)
                }
            )
        else:
            print("MT5 initialized, but account information is unavailable.")

        return True

    def _ensure_symbol_selected(self, symbol):
        info = self.mt5.symbol_info(symbol)
        if info is None:
            return False
        if getattr(info, "visible", False):
            return True
        return bool(self.mt5.symbol_select(symbol, True))

    def _fill_mode_name(self, mode):
        mapping = {
            getattr(self.mt5, "ORDER_FILLING_FOK", 0): "FOK",
            getattr(self.mt5, "ORDER_FILLING_IOC", 1): "IOC",
            getattr(self.mt5, "ORDER_FILLING_RETURN", 2): "RETURN",
            getattr(self.mt5, "ORDER_FILLING_BOC", 3): "BOC"
        }
        return mapping.get(mode, f"UNKNOWN({mode})")

    def _resolve_filling_mode_candidates(self, symbol, is_pending):
        info = self.mt5.symbol_info(symbol)
        filling_flags = int(getattr(info, "filling_mode", 0) or 0) if info else 0
        execution_mode = getattr(info, "trade_exemode", None) if info else None

        candidates = []

        def add(mode):
            if mode is None or mode in candidates:
                return
            candidates.append(mode)

        order_fok = getattr(self.mt5, "ORDER_FILLING_FOK", None)
        order_ioc = getattr(self.mt5, "ORDER_FILLING_IOC", None)
        order_return = getattr(self.mt5, "ORDER_FILLING_RETURN", None)

        if is_pending:
            add(order_return)
        else:
            market_execution = getattr(self.mt5, "SYMBOL_TRADE_EXECUTION_MARKET", None)
            if execution_mode != market_execution:
                add(order_return)

        if filling_flags & 1:
            add(order_fok)
        if filling_flags & 2:
            add(order_ioc)

        if not candidates:
            if is_pending:
                add(order_return)
            add(order_fok)
            add(order_ioc)

        return candidates

    def _send_order_with_supported_filling(self, symbol, request, is_pending):
        invalid_fill_retcode = getattr(self.mt5, "TRADE_RETCODE_INVALID_FILL", 10030)
        candidates = self._resolve_filling_mode_candidates(symbol, is_pending)
        last_result = None
        chosen_fill_mode = None

        for fill_mode in candidates:
            chosen_fill_mode = fill_mode
            request["type_filling"] = fill_mode
            result = self.mt5.order_send(request)
            last_result = result
            if result.retcode != invalid_fill_retcode:
                return result, chosen_fill_mode
            print(f"MT5 rejected filling mode {self._fill_mode_name(fill_mode)} for {symbol}; trying next mode.")

        return last_result, chosen_fill_mode

    def _execute(self, action, **kwargs):
        if not self.connected or not self.is_windows:
            if self.is_mock_execution_allowed():
                return self._mock_execute(action, **kwargs)

            if action == "price":
                return None

            return {
                "status": "error",
                "message": "Execution bridge is unavailable and mock execution is disabled",
                "mock": False
            }
            
        if action == "order":
            result = self._execute_order(**kwargs)
            if result.get("status") == "success":
                publish_action = "OPEN_POSITION"
                normalized_type = (kwargs.get("order_type") or "market").lower()
                if normalized_type in {"limit", "stop", "stop_loss"}:
                    publish_action = "PENDING_ORDER_ACCEPTED"
                publish_kwargs = dict(kwargs)
                if result.get("executed_price") is not None:
                    publish_kwargs["executed_price"] = result["executed_price"]
                publish_kwargs["event_id"] = result.get("event_id")
                publish_kwargs["mock"] = result.get("mock", False)
                self._publish_settlement(result.get("ticket"), publish_kwargs, publish_action, 0)
            return result
        elif action == "cancel":
            return self._cancel_order(**kwargs)
        elif action == "amend":
            return self._amend_order(**kwargs)
        elif action == "price":
            return self._get_price(**kwargs)
        else:
            raise ValueError(f"Unknown action: {action}")
            
    def _publish_settlement(self, ticket, kwargs, action, pnl=0):
        try:
            event_id = kwargs.get("event_id") or f"trade_evt_{uuid.uuid4().hex}"
            payload = {
                "eventId": event_id,
                "userId": kwargs.get("user_id", "default_user"),    
                "ticket": ticket,
                "asset": kwargs.get("symbol"),
                "assetClass": kwargs.get("asset_class", "INTRADAY"),
                "type": kwargs.get("order_type", "MARKET").upper(),
                "direction": kwargs.get("direction", "BUY").upper(),
                "volume": kwargs.get("volume"),
                "price": kwargs.get("executed_price") or kwargs.get("price") or 0.0,
                "externalOrderId": kwargs.get("external_order_id"),
                "action": action,
                "pnl": pnl,
                "occurredAt": int(time.time()),
                "mock": kwargs.get("mock", False)
            }
            encoded_payload = json.dumps(payload)
            redis_client.xadd(self.trade_event_stream_key, {"payload": encoded_payload})
            redis_client.lpush(self.legacy_trade_fill_queue_key, encoded_payload)
        except Exception as e:
            print("Redis publish error:", e)

    def _execute_order(self, symbol, order_type, direction, volume, price=None, sl=None, tp=None, user_id=None, asset_class=None, external_order_id=None, **_ignored_kwargs):
        if not self._ensure_symbol_selected(symbol):
            return {
                "status": "error",
                "message": f"Symbol {symbol} is not available in the MT5 terminal or Market Watch",
                "mock": False
            }

        normalized_type = (order_type or "market").lower()
        normalized_direction = (direction or "buy").lower()

        if normalized_type == "limit":
            mt5_action = self.mt5.TRADE_ACTION_PENDING
            mt5_type = self.mt5.ORDER_TYPE_BUY_LIMIT if normalized_direction == 'buy' else self.mt5.ORDER_TYPE_SELL_LIMIT
        elif normalized_type in {"stop", "stop_loss"}:
            mt5_action = self.mt5.TRADE_ACTION_PENDING
            mt5_type = self.mt5.ORDER_TYPE_BUY_STOP if normalized_direction == 'buy' else self.mt5.ORDER_TYPE_SELL_STOP
        else:
            mt5_action = self.mt5.TRADE_ACTION_DEAL
            mt5_type = self.mt5.ORDER_TYPE_BUY if normalized_direction == 'buy' else self.mt5.ORDER_TYPE_SELL
        
        is_pending = normalized_type in {"limit", "stop", "stop_loss"}

        request = {
            "action": mt5_action,
            "symbol": symbol,
            "volume": float(volume),
            "type": mt5_type,
            "magic": 100,
            "comment": "Alpharive Execution",
            "type_time": self.mt5.ORDER_TIME_GTC,
        }
        
        if price:
            request["price"] = price
        if sl:
            request["sl"] = sl
        if tp:
            request["tp"] = tp
            
        result, chosen_fill_mode = self._send_order_with_supported_filling(symbol, request, is_pending)
        if result.retcode != self.mt5.TRADE_RETCODE_DONE:
            return {
                "status": "error",
                "message": result.comment,
                "mock": False,
                "filling_mode": self._fill_mode_name(chosen_fill_mode) if chosen_fill_mode is not None else None
            }
            
        ticket = result.order or getattr(result, "deal", None)
        executed_price = getattr(result, "price", None) or price
        return {
            "status": "success",
            "ticket": ticket,
            "executed_price": executed_price,
            "mock": False,
            "event_id": f"trade_evt_{uuid.uuid4().hex}",
            "user_id": user_id,
            "asset_class": asset_class,
            "external_order_id": external_order_id,
            "filling_mode": self._fill_mode_name(chosen_fill_mode) if chosen_fill_mode is not None else None
        }

    def _cancel_order(self, ticket, order_type="market"):
        normalized_type = (order_type or "market").lower()

        if not self.connected or not self.is_windows:
            return {"status": "cancelled", "ticket": ticket, "mock": True}

        if normalized_type not in {"limit", "stop", "stop_loss"}:
            return {"status": "error", "message": "Broker cancel currently supported for pending MT5 orders only", "mock": False}

        request = {
            "action": self.mt5.TRADE_ACTION_REMOVE,
            "order": int(ticket),
            "comment": "Alpharive Cancel"
        }

        result = self.mt5.order_send(request)
        if result.retcode != self.mt5.TRADE_RETCODE_DONE:
            return {"status": "error", "message": result.comment, "mock": False}

        return {"status": "cancelled", "ticket": int(ticket), "mock": False}

    def _amend_order(self, ticket, order_type="market", price=None, sl=None, tp=None, volume=None, **_ignored_kwargs):
        normalized_type = (order_type or "market").lower()

        if not self.connected or not self.is_windows:
            if self.is_mock_execution_allowed():
                return {"status": "amended", "ticket": ticket, "mock": True}
            return {"status": "error", "message": "Execution bridge is unavailable and mock execution is disabled", "mock": False}

        if normalized_type not in {"limit", "stop", "stop_loss"}:
            return {"status": "error", "message": "Broker amend currently supported for pending MT5 orders only", "mock": False}

        request = {
            "action": self.mt5.TRADE_ACTION_MODIFY,
            "order": int(ticket)
        }
        if price is not None:
            request["price"] = float(price)
        if sl is not None:
            request["sl"] = float(sl)
        if tp is not None:
            request["tp"] = float(tp)
        if volume is not None:
            request["volume"] = float(volume)

        result = self.mt5.order_send(request)
        if result.retcode != self.mt5.TRADE_RETCODE_DONE:
            return {"status": "error", "message": result.comment, "mock": False}

        return {"status": "amended", "ticket": int(ticket), "mock": False}

    def _get_price(self, symbol):
        if not self._ensure_symbol_selected(symbol):
            return None
        tick = self.mt5.symbol_info_tick(symbol)
        if tick:
            return {"symbol": symbol, "bid": tick.bid, "ask": tick.ask, "last": getattr(tick, "last", None), "time": tick.time, "mock": False}
        return None

    def _mock_execute(self, action, **kwargs):
        # High fidelity mock for MacOS/Linux
        import random
        import time
        if action == "order":
            ticket = random.randint(10000, 99999)
            requested_price = kwargs.get("price")
            if requested_price:
                executed_price = requested_price
            else:
                symbol = kwargs.get("symbol", "EURUSD")
                base_price = 1.0500 if "EUR" in symbol else 50000.0
                executed_price = base_price + random.uniform(-0.0010, 0.0010)
            result = {
                "status": "success",
                "ticket": ticket,
                "executed_price": executed_price,
                "mock": True,
                "event_id": f"trade_evt_{uuid.uuid4().hex}"
            }
            publish_action = "OPEN_POSITION"
            normalized_type = (kwargs.get("order_type") or "market").lower()
            if normalized_type in {"limit", "stop", "stop_loss"}:
                publish_action = "PENDING_ORDER_ACCEPTED"
            publish_kwargs = dict(kwargs)
            publish_kwargs["executed_price"] = executed_price
            publish_kwargs["event_id"] = result["event_id"]
            publish_kwargs["mock"] = True
            self._publish_settlement(ticket, publish_kwargs, publish_action, 0)
            return result
        elif action == "cancel":
            return {"status": "cancelled", "ticket": kwargs.get("ticket"), "mock": True}
        elif action == "price":
            symbol = kwargs.get("symbol", "EURUSD")
            base_price = 1.0500 if "EUR" in symbol else 50000.0
            bid = base_price + random.uniform(-0.0010, 0.0010)
            ask = bid + 0.0002
            return {"symbol": symbol, "bid": bid, "ask": ask, "last": round((bid + ask) / 2, 8), "time": int(time.time()), "mock": True}
