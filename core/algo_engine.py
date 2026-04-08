import asyncio
from schemas.db import AlgoOrderState
from core.database import db
from datetime import datetime, timezone
import uuid

class AlgoEngine:
    def __init__(self, mt5_bridge):
        self.bridge = mt5_bridge
        self.running_tasks = {}

    async def initialize(self):
        """Recover active algorithm states from MongoDB on startup."""
        if db.db is None:
            return
            
        active_orders = db.db.algo_orders.find({"status": "active"})
        async for state_doc in active_orders:
            # Reconstruct the Pydantic model
            state = AlgoOrderState(**state_doc)
            self._start_slicer_task(state)
            print(f"Recovered {state.algo_type.upper()} Algorithmic Order: {state.algo_id}")

    async def start_new_algo(self, request_data) -> str:
        """Entrypoint for a new algorithmic order from the HTTP router."""
        algo_id = str(uuid.uuid4())
        state = AlgoOrderState(
            algo_id=algo_id,
            user_id=request_data.user_id,
            symbol=request_data.symbol,
            order_type=request_data.order_type,
            direction=request_data.direction,
            total_volume=request_data.volume,
            remaining_volume=request_data.volume,
            price=request_data.price,
            algo_type=request_data.algo_type.lower(),
            display_volume=request_data.display_volume,
            end_time=request_data.end_time
        )

        if db.db is not None:
            await db.db.algo_orders.insert_one(state.model_dump())
            
        self._start_slicer_task(state)
        return algo_id

    def _start_slicer_task(self, state: AlgoOrderState):
        if state.algo_type == "iceberg":
            task = asyncio.create_task(self._iceberg_loop(state))
        elif state.algo_type in {"vwap", "twap"}:
            task = asyncio.create_task(self._vwap_loop(state))
        else:
            return
            
        self.running_tasks[state.algo_id] = task

    async def _update_db(self, state: AlgoOrderState):
        if db.db is not None:
            await db.db.algo_orders.update_one(
                {"algo_id": state.algo_id},
                {"$set": state.model_dump()}
            )

    async def _iceberg_loop(self, state: AlgoOrderState):
        """
        Drips a large order in tiny limit/market chunks (display_volume) sequentially.
        """
        while state.remaining_volume > 0 and state.status == "active":
            chunk = min(state.display_volume or 1.0, state.remaining_volume)
            
            result = await self.bridge.place_order(
                symbol=state.symbol,
                order_type=state.order_type,
                direction=state.direction,
                volume=chunk,
                price=state.price
            )
            
            if result.get("status") == "success":
                state.executed_volume = round(state.executed_volume + chunk, 2)
                state.remaining_volume = round(state.remaining_volume - chunk, 2)
                if result.get("ticket"):
                    state.child_tickets.append(result["ticket"])
                
                state.updated_at = datetime.now(timezone.utc)
                if state.remaining_volume <= 0:
                    state.status = "completed"
                    
                await self._update_db(state)
            else:
                state.status = "error"
                await self._update_db(state)
                break
            
            # Simple algorithmic variance delay
            await asyncio.sleep(2)

    async def _vwap_loop(self, state: AlgoOrderState):
        """
        (Naive VWAP simulator): Divides volume linearly over remaining time.
        In heavy production, this reads statistical historical volume curves.
        """
        if not state.end_time:
            state.status = "error"
            await self._update_db(state)
            return
            
        while state.remaining_volume > 0 and state.status == "active":
            now = datetime.now(timezone.utc)
            # Ensure end_time is timezone aware for subtraction
            end_tz = state.end_time if state.end_time.tzinfo else state.end_time.replace(tzinfo=timezone.utc)
            remaining_time = (end_tz - now).total_seconds()
            
            if remaining_time <= 0:
                chunk = state.remaining_volume
            else:
                # Distribute slice over time (e.g. fire a chunk every 60 seconds)
                slices_left = int(remaining_time / 60)
                if slices_left < 1: slices_left = 1
                chunk = state.remaining_volume / slices_left
                chunk = round(chunk, 2)
                    
            if chunk < 0.01:
                chunk = 0.01

            result = await self.bridge.place_order(
                symbol=state.symbol, order_type=state.order_type,
                direction=state.direction, volume=chunk, price=state.price
            )
            
            if result.get("status") == "success":
                state.executed_volume = round(state.executed_volume + chunk, 2)
                state.remaining_volume = round(state.remaining_volume - chunk, 2)
                if result.get("ticket"):
                    state.child_tickets.append(result["ticket"])
                
                state.updated_at = datetime.now(timezone.utc)
                if state.remaining_volume <= 0:
                    state.status = "completed"
                    
                await self._update_db(state)
            else:
                state.status = "error"
                await self._update_db(state)
                break
                
            await asyncio.sleep(60)
