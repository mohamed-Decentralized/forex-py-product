import requests
import time
import json

BASE_URL = "http://127.0.0.1:8000"

def print_response(title, response):
    print(f"\n{'='*50}")
    print(f"--- {title} ---")
    print(f"Status Code: {response.status_code}")
    try:
        print(json.dumps(response.json(), indent=2))
    except:
        print(response.text)
    print(f"{'='*50}\n")

def test_market_order():
    """Test standard instant execution"""
    payload = {
        "user_id": "demo_tester_001",
        "symbol": "EURUSD",       # Ensure this symbol is visible in your MT5 Market Watch
        "action": "BUY",
        "volume": 0.1,            # 0.1 Lots
        "order_type": "MARKET"
    }
    print("Placing Standard Market BUY Order...")
    res = requests.post(f"{BASE_URL}/trade/execute", json=payload)
    print_response("Market Order Result", res)

def test_pending_order():
    """Test Limit Order with Stop Loss and Take Profit"""
    payload = {
        "user_id": "demo_tester_001",
        "symbol": "EURUSD",
        "action": "SELL",
        "volume": 0.5,
        "order_type": "LIMIT",
        "price": 1.15000,         # Sell if price reaches here
        "sl": 1.16000,            # Stop Loss
        "tp": 1.14000             # Take Profit
    }
    print("Placing Pending LIMIT Order with SL/TP...")
    res = requests.post(f"{BASE_URL}/trade/execute", json=payload)
    print_response("Pending Order Result", res)

def test_iceberg_algo():
    """Test Iceberg Algorithm (Slicing 5 lots into 0.5 chunks)"""
    payload = {
        "user_id": "demo_tester_002",
        "symbol": "GBPUSD",
        "action": "BUY",
        "volume": 5.0,            # Huge volume
        "order_type": "ICEBERG"
    }
    print("Initializing ICEBERG Algorithmic Slicer (5.0 Lots)...")
    res = requests.post(f"{BASE_URL}/trade/execute", json=payload)
    print_response("Iceberg Engine Initialized", res)

def test_vwap_algo():
    """Test Volume Weighted Average Price Engine"""
    payload = {
        "user_id": "demo_tester_003",
        "symbol": "XAUUSD",       # Gold
        "action": "SELL",
        "volume": 3.0,
        "order_type": "VWAP"
    }
    print("Initializing VWAP Smart Execution (3.0 Lots)...")
    res = requests.post(f"{BASE_URL}/trade/execute", json=payload)
    print_response("VWAP Engine Initialized", res)

def check_system_health():
    try:
        res = requests.get(f"{BASE_URL}/")
        print("Trade Service is Online:", res.json())
        return True
    except requests.exceptions.ConnectionError:
        print(f"FAILURE: Cannot connect to {BASE_URL}. Ensure uvicorn main:app is running.")
        return False

if __name__ == "__main__":
    print("Starting MT5 Trading Strategy Integration Test...")
    if check_system_health():
        time.sleep(1)
        test_market_order()
        time.sleep(2)
        test_pending_order()
        time.sleep(2)
        test_iceberg_algo()
        time.sleep(2)
        test_vwap_algo()
        print("Integration Test Complete. Check your MT5 Platform (Toolbox -> Trade tab) to see active executions.")
