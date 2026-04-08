import asyncio
from datetime import datetime, timezone
import json
from core.database import db
from core.mt5_engine import redis_client
from core.market_data_service import market_data_service
from schemas.trading import AssetClass, InstrumentPayload

class QuickTradeBot:
    def __init__(self, mt5_bridge):
        self.bridge = mt5_bridge
        self.running_task = None

    async def initialize(self):
        if db.db is None:
            return
        self.running_task = asyncio.create_task(self._bot_loop())
        print("Quick Trade Win/Loss Bot Started")

    async def _bot_loop(self):
        while True:
            if db.db is None:
                await asyncio.sleep(5)
                continue

            try:
                now = datetime.now(timezone.utc)
                pending_trades = db.db.quicktrades.find({
                    "status": "PENDING",
                    "expiresAt": {"$lte": now}
                })

                async for trade in pending_trades:
                    await self._settle_trade(trade)

            except Exception as e:
                pass
            
            await asyncio.sleep(2)

    async def _settle_trade(self, trade):
        symbol = trade["asset"]
        direction = trade["direction"]
        entry = float(str(trade["entryPrice"]))
        stake = float(str(trade["stakeAmount"]))
        payout_pct = float(trade.get("payoutPercentage", 85))
        asset_class_raw = str(trade.get("assetClass") or "CRYPTO").upper()
        exchange = trade.get("exchange")
        venue = trade.get("venue") or exchange or "MT5"
        reference_price = float(str(trade.get("closePrice") or entry))

        try:
            asset_class = AssetClass[asset_class_raw]
        except KeyError:
            asset_class = AssetClass.CRYPTO

        instrument = InstrumentPayload(
            symbol=symbol,
            asset_class=asset_class,
            venue=venue,
            exchange=exchange,
            reference_price=reference_price
        )
        quote = await market_data_service.get_quote(instrument, force_refresh=True)
        close_price = quote.last or quote.bid or quote.ask or reference_price
        if not close_price or close_price <= 0:
            return

        if abs(close_price - entry) <= max(entry * 0.000001, 0.000001):
            status = "VOID"
        elif direction == "UP":
            status = "WON" if close_price > entry else "LOST"
        else:
            status = "WON" if close_price < entry else "LOST"

        payout = (stake * payout_pct / 100) if status == "WON" else 0

        payload = {
            "userId": str(trade["user"]),
            "tradeId": str(trade["_id"]),
            "action": "QUICK_TRADE_SETTLE",
            "status": status,
            "closePrice": close_price,
            "payout": payout,
            "asset": symbol
        }
        redis_client.lpush("trade_fills", json.dumps(payload))
