const path = require("node:path");

const serviceRoot = __dirname;
const pythonBin = process.env.TRADE_SERVICE_PYTHON || path.join(serviceRoot, "venv", "Scripts", "python.exe");
const port = String(process.env.PORT || "5002");

module.exports = {
  apps: [
    {
      name: "alpharive-trade-service",
      cwd: serviceRoot,
      script: pythonBin,
      args: ["-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", port],
      interpreter: "none",
      exec_mode: "fork",
      autorestart: true,
      max_restarts: 10,
      min_uptime: "10s",
      kill_timeout: 10000,
      windowsHide: true,
      env: {
        PYTHONUNBUFFERED: "1",
        PORT: port
      }
    }
  ]
};
