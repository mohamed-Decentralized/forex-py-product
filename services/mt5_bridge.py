import asyncio
from core.mt5_engine import MT5Engine

class MT5Bridge:
    def __init__(self):
        self.engine = MT5Engine()
    
    def initialize(self):
        self.engine.start() # Start the background safely
        return True
        
    def shutdown(self):
        pass

    async def get_market_prices(self, symbol: str):
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.engine.req_queue.put(("price", {"symbol": symbol}, future, loop))
        return await future

    async def place_order(
        self,
        symbol: str,
        order_type: str,
        direction: str,
        volume: float,
        price=None,
        sl=None,
        tp=None,
        user_id=None,
        asset_class=None,
        external_order_id=None,
        **extra_kwargs
    ):
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        kwargs = {
            "symbol": symbol, "order_type": order_type, "direction": direction,
            "volume": volume, "price": price, "sl": sl, "tp": tp,
            "user_id": user_id, "asset_class": asset_class, "external_order_id": external_order_id
        }
        kwargs.update(extra_kwargs)
        self.engine.req_queue.put(("order", kwargs, future, loop))
        return await future

    async def cancel_order(self, ticket: int, order_type: str = "market"):
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        kwargs = {
            "ticket": ticket,
            "order_type": order_type
        }
        self.engine.req_queue.put(("cancel", kwargs, future, loop))
        return await future

    async def amend_order(self, ticket: int, order_type: str = "market", price=None, sl=None, tp=None, volume=None, **extra_kwargs):
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        kwargs = {
            "ticket": ticket,
            "order_type": order_type,
            "price": price,
            "sl": sl,
            "tp": tp,
            "volume": volume
        }
        kwargs.update(extra_kwargs)
        self.engine.req_queue.put(("amend", kwargs, future, loop))
        return await future
