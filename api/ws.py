from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import asyncio
import json
from services.bridge_instance import mt5_bridge

router = APIRouter()

class ConnectionManager:
    def __init__(self):
        self.active_connections = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

manager = ConnectionManager()

@router.websocket("/market-data")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    streaming_task = None
    try:
        while True:
            data = await websocket.receive_text()
            try:
                req = json.loads(data)
                if req.get("action") == "subscribe":
                    symbols = req.get("symbols", [])
                    if streaming_task:
                        streaming_task.cancel()
                    streaming_task = asyncio.create_task(stream_prices(websocket, symbols))
            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        manager.disconnect(websocket)
        if streaming_task:
            streaming_task.cancel()

async def stream_prices(websocket: WebSocket, symbols: list):
    try:
        while True:
            for symbol in symbols:
                price = await mt5_bridge.get_market_prices(symbol)
                if price:
                    await websocket.send_json({"event": "price_update", "data": price})
            await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass
