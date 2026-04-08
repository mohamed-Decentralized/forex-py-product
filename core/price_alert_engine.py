import asyncio
from core.database import db
from core.mt5_engine import redis_client
import json

class PriceAlertEngine:
    def __init__(self, mt5_bridge):
        self.bridge = mt5_bridge
        self.running_task = None

    async def initialize(self):
        if db.db is None:
            return
        self.running_task = asyncio.create_task(self._watcher_loop())
        print("Price Alert Engine Watcher Started")

    async def _watcher_loop(self):
        while True:
            if db.db is None:
                await asyncio.sleep(5)
                continue

            try:
                alerts = db.db.pricealerts.find({"isTriggered": False})
                async for alert in alerts:
                    symbol = alert.get("symbol")
                    if not symbol: continue
                    
                    price_info = await self.bridge.get_market_prices(symbol)
                    if not price_info: continue

                    live_price = price_info["bid"]
                    target = float(str(alert["targetPrice"]))
                    cond = alert["condition"]

                    triggered = False
                    if cond == 'GREATER_THAN' and live_price >= target:
                        triggered = True
                    elif cond == 'LESS_THAN' and live_price <= target:
                        triggered = True

                    if triggered:
                        await db.db.pricealerts.update_one(
                            {"_id": alert["_id"]},
                            {"$set": {"isTriggered": True}}
                        )
                        redis_client.lpush("price_alerts_triggered", json.dumps({
                            "userId": str(alert["user"]),
                            "symbol": symbol,
                            "targetPrice": target,
                            "livePrice": live_price
                        }))
            except Exception as e:
                pass
            
            await asyncio.sleep(3)
