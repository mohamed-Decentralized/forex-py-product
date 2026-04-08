import unittest

from core.trading_core import preview_order, HTTPException
from schemas.trading import (
    InstrumentPayload,
    OrderPreviewRequest,
    AssetClass,
    OrderType,
    OrderDirection,
)


class TradingCorePreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_market_order_preview_returns_positive_margin(self):
        request = OrderPreviewRequest(
            user_id="user-1",
            instrument=InstrumentPayload(
                symbol="EURUSD",
                asset_class=AssetClass.FOREX,
                reference_price=1.1,
                margin_requirement=1.0,
                max_leverage=100.0
            ),
            order_type=OrderType.MARKET,
            direction=OrderDirection.BUY,
            volume=1.0
        )

        preview = await preview_order(request)

        self.assertEqual(preview.route_target, "MT5")
        self.assertGreater(preview.required_margin, 0)
        self.assertGreater(preview.notional_value, 0)

    async def test_gtt_preview_uses_gtt_engine_route(self):
        request = OrderPreviewRequest(
            user_id="user-2",
            instrument=InstrumentPayload(
                symbol="INFY",
                asset_class=AssetClass.STOCKS,
                reference_price=1500.0,
                supported_order_types=["MARKET", "LIMIT", "STOP", "GTT"]
            ),
            order_type=OrderType.GTT,
            direction=OrderDirection.BUY,
            volume=2.0,
            price=1490.0
        )

        preview = await preview_order(request)

        self.assertEqual(preview.route_target, "GTT_ENGINE")
        self.assertEqual(preview.state, "accepted")

    async def test_bracket_order_requires_both_sl_and_tp(self):
        request = OrderPreviewRequest(
            user_id="user-3",
            instrument=InstrumentPayload(
                symbol="XAUUSD",
                asset_class=AssetClass.COMMODITIES,
                reference_price=2350.0
            ),
            order_type=OrderType.BRACKET,
            direction=OrderDirection.BUY,
            volume=1.0,
            price=2350.0,
            sl=2300.0
        )

        with self.assertRaises(HTTPException):
            await preview_order(request)

    async def test_mutual_fund_rejects_gtt_preview(self):
        request = OrderPreviewRequest(
            user_id="user-4",
            instrument=InstrumentPayload(
                symbol="MF001",
                asset_class=AssetClass.MUTUAL_FUNDS,
                reference_price=42.0
            ),
            order_type=OrderType.GTT,
            direction=OrderDirection.BUY,
            volume=10.0,
            price=42.0
        )

        with self.assertRaises(HTTPException):
            await preview_order(request)


if __name__ == "__main__":
    unittest.main()
