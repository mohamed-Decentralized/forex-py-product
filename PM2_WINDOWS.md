# Trade Service PM2 Start (Windows)

Use this when running the separated `trade-service` on a dedicated Windows server.

## 1. Prerequisites

- Node.js installed on Windows
- PM2 installed globally:
  - `npm install -g pm2`
- Python environment ready for the service:
  - `py -m venv venv`
  - `venv\Scripts\python -m pip install -r requirements.txt`
  - `venv\Scripts\python -m pip install MetaTrader5`
- A populated `.env` file in this directory

## 2. Start With PM2

From the `backend\trade-service` directory:

```powershell
.\start-pm2.ps1
```

If your Python executable is not `venv\Scripts\python.exe`, pass it explicitly:

```powershell
.\start-pm2.ps1 -PythonPath "C:\path\to\python.exe"
```

## 3. Direct PM2 Commands

You can also run PM2 directly:

```powershell
pm2 start ecosystem.config.cjs --only alpharive-trade-service
pm2 save
pm2 status
pm2 logs alpharive-trade-service
```

## 4. Useful PM2 Operations

Restart:

```powershell
pm2 restart alpharive-trade-service --update-env
```

Stop:

```powershell
pm2 stop alpharive-trade-service
```

Delete:

```powershell
pm2 delete alpharive-trade-service
```

## 5. Health Checks

After start, verify:

- `http://127.0.0.1:5002/health`
- `http://127.0.0.1:5002/api/trading-core/health`

Expected for live MT5 mode:

- `broker_connected: true`
- `mock_execution_allowed: false`

## 6. Mac Node Backend Integration

Point the Node backend to this Windows trade-service with:

```env
PYTHON_ENGINE_URL=http://<windows-server-ip>:5002
```

If Node and the Windows trade-service need shared settlement events, they must use the same reachable Redis instance.
