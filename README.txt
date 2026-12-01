BTC SMC Intelligence — TradingView chart edition (paper-only)

Files are at repository root: main.py, requirements.txt, README.txt.

HostKB configuration:
- Root Directory: empty (repository root)
- Build: pip install -r requirements.txt
- Start: uvicorn main:app --host 0.0.0.0 --port $PORT
- Visibility: Public

Dashboard features:
- Embedded TradingView BTCUSDT chart, 5-minute interval.
- Announcements for simplified BOS, FVG, partial/full FVG fill, IFVG invalidation, paper entry/exit, and SL update events.
- Exactly one simulated stop-loss and one simulated take-profit per active paper setup.
- Green/red risk-reward bar and recent FVG zone status list.
- SL can trail beyond a newly formed same-direction FVG edge (heuristic).

Important limitations:
- TradingView is embedded for chart display only. It does NOT supply the backend strategy's candle feed.
- Backend still uses Binance public BTCUSDT 5-minute WebSocket data. If HostKB blocks outbound WSS, the analysis engine will show reconnecting and announcements will not update.
- The SMC rules are simplified educational heuristics, not a validated trading strategy. FVG/BOS/CHOCH/IFVG labels can be inaccurate. This is paper simulation only; no exchange keys, real orders, or account connection.
- No historical candles are preloaded; analysis begins after market feed connection and closed candles arrive.

If connection says Connection refused, ask HostKB whether outbound secure WebSocket (WSS) is allowed, or host the backend somewhere that explicitly supports outbound WSS. The TradingView chart may still display independently in the browser.
