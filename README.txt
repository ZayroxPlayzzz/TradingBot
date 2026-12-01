BTC SMC + TradingView Paper Dashboard (updated)

FILES
- main.py
- requirements.txt
- README.txt

HOSTKB DEPLOYMENT
1. Replace the files in your GitHub repository root with these files.
2. Build command: pip install -r requirements.txt
3. Start command: uvicorn main:app --host 0.0.0.0 --port $PORT
4. Redeploy/restart the service.

WHAT CHANGED
- Loads up to 300 recent CLOSED BTCUSDT 5-minute candles from Binance public market data on startup.
- Adds a QUICK ANALYZE button that replays/re-analyses the loaded closed candles from a clean strategy state and publishes an analysis announcement.
- Adds an SMC chart using the same public candles, with FVG boundary lines, BOS/CHOCH/liquidity/FVG/IFVG/event markers, and single Entry/SL/TP lines.
- Keeps the TradingView BTCUSDT 5-minute embed below the annotated SMC chart.
- Shows a simple illustrative closed paper P&L total.
- A matching open paper LONG is closed when its bullish FVG is invalidated into an IFVG condition; a matching open paper SHORT is closed when its bearish FVG is invalidated. This is announced.
- Maintains one SL and one TP per simulated setup.

IMPORTANT LIMITATIONS
- Educational paper simulation only. No real orders and no exchange account connection.
- SMC rules are simplified heuristics, not validated trading signals. The quick scan does not guarantee a trade; it reports only what these rules detect.
- FVG is approximated with a simple three-candle gap. BOS/CHOCH and liquidity sweep are also simplified.
- The annotated SMC chart is the dashboard's own chart using public Binance candles. The embedded TradingView chart is separate and does not expose TradingView's internal data to the strategy.
- If HostKB blocks outbound HTTPS/WebSocket requests, history/live updates may fail. Check /api/state for history_error or connection/error fields, and ask HostKB support whether outbound HTTPS and WSS are permitted.
- P&L is a rough price-difference estimate, not account profit. It excludes position sizing, fees, spread, slippage, and funding.
