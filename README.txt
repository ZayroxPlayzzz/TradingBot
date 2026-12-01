BTC SMC Intelligence — flat-file deployment package

This package intentionally contains files only (no folders):
- main.py: FastAPI server, paper-only SMC heuristic, dashboard HTML and chart
- requirements.txt: Python dependencies

Host configuration:
- Root directory: leave EMPTY (repository root)
- Build command: pip install -r requirements.txt
- Start command: uvicorn main:app --host 0.0.0.0 --port $PORT
- Visibility: Public (if you want a public website)

The server hosts the frontend and backend together, so the chart uses a same-origin
WebSocket and does not need a separate frontend service or localhost URL.

Important:
- Paper simulation only. No exchange API keys and no real orders.
- Uses public Binance BTCUSDT 5-minute kline WebSocket.
- Strategy logic is a simplified educational prototype, not validated or guaranteed.
- Chart starts receiving data after the next fully closed 5-minute candle; no historical preload.
