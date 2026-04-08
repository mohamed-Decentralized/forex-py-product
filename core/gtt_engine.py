import asyncio
from core.database import db
from datetime import datetime, timezone
import uuid

class GTTEngine:
    def __init__(self, mt5_bridge):
        self.bridge = mt5_bridge
        self.running_task = None

    async def initialize(self):
        """Recover active GTT states from MongoDB and start watcher loop."""
        if db.db is None:
            return
        self.running_task = asyncio.create_task(self._gtt_watcher_loop())
        print("GTT Engine Watcher Started")

    async def register_gtt_order(self, request_data) -> str:
        """Saves a dormant Good-Till-Triggered order into MongoDB without executing."""
        gtt_id = str(uuid.uuid4())
        
        document = {
            "gtt_id": gtt_id,
            "user_id": request_data.user_id,
            "external_order_id": getattr(request_data, "external_order_id", None),
            "symbol": request_data.symbol,
            "order_type": "market",
            "direction": request_data.direction,
            "volume": request_data.volume,
            "trigger_price": request_data.price,
            "sl": request_data.sl,
            "tp": request_data.tp,
            "asset_class": getattr(request_data, "asset_class", "FOREX"),
            "status": "sleeping",
            "created_at": datetime.now(timezone.utc)
        }

        if db.db is not None:
            await db.db.gtt_orders.insert_one(document)
            
        return gtt_id

    async def _gtt_watcher_loop(self):
        """Continuously polls prices and wakes up sleeping orders."""
        while True:
            if db.db is None:
                await asyncio.sleep(5)
                continue

            try:
                # Find all active GTTs
                gtts = db.db.gtt_orders.find({"status": "sleeping"})
                async for gtt in gtts:
                    # Get live price
                    price_info = await self.bridge.get_market_prices(gtt["symbol"])
                    if not price_info:
                        continue
                        
                    live_bid = price_info["bid"]
                    live_ask = price_info["ask"]
                    
                    trigger = gtt["trigger_price"]
                    direction = gtt["direction"]
                    
                    # Basic GTT Trigger Logic
                    is_triggered = False
                    if direction == "buy" and live_ask <= trigger:
                        is_triggered = True
                    elif direction == "sell" and live_bid >= trigger:
                        is_triggered = True
                        
                    if is_triggered:
                        # 1. Update DB to prevent duplicate triggers
                        await db.db.gtt_orders.update_one(
                            {"gtt_id": gtt["gtt_id"]}, 
                            {"$set": {"status": "triggered", "triggered_at": datetime.now(timezone.utc)}}
                        )
                        
                        # 2. Fire the Market Order
                        result = await self.bridge.place_order(
                            symbol=gtt["symbol"],
                            order_type=gtt["order_type"],
                            direction=gtt["direction"],
                            volume=gtt["volume"],
                            price=None, # Market execution
                            sl=gtt["sl"],
                            tp=gtt["tp"],
                            user_id=gtt["user_id"],
                            asset_class=gtt.get("asset_class", "FOREX"),
                            external_order_id=gtt.get("external_order_id")
                        )
                        
            except Exception as e:
                pass
                
            await asyncio.sleep(2)
