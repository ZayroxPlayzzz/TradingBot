import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Optional

import websockets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

@dataclass
class Zone:
    direction: str
    low: float
    high: float
    created_at: int
    filled: bool = False
    invalidated: bool = False

@dataclass
class State:
    candles: list = field(default_factory=list)
    zones: list = field(default_factory=list)
    events: list = field(default_factory=list)
    trade: Optional[dict] = None
    pivot_high: Optional[float] = None
    pivot_low: Optional[float] = None

class SMCStrategy:
    """Educational heuristic engine. Paper simulation only; not a trading signal."""
    def __init__(self):
        self.s = State()

    def event(self, candle, kind, message, level="info"):
        self.s.events.append({
            "time": candle["time"], "kind": kind,
            "message": message, "level": level
        })
        self.s.events = self.s.events[-100:]

    def on_candle(self, c):
        s = self.s
        s.candles.append(c)
        s.candles = s.candles[-300:]
        n = len(s.candles)

        # Three-candle fair value gap (simplified educational heuristic).
        if n >= 3:
            a, _, last = s.candles[-3:]
            if a["high"] < last["low"]:
                z = Zone("BULLISH", a["high"], last["low"], c["time"])
                s.zones.append(z)
                self.event(c, "FVG", f"Bullish FVG {z.low:.2f}–{z.high:.2f}")
            elif a["low"] > last["high"]:
                z = Zone("BEARISH", last["high"], a["low"], c["time"])
                s.zones.append(z)
                self.event(c, "FVG", f"Bearish FVG {z.low:.2f}–{z.high:.2f}")
        s.zones = s.zones[-40:]

        for z in s.zones:
            if z.filled or z.invalidated or z.created_at == c["time"]:
                continue
            if c["low"] <= z.high and c["high"] >= z.low:
                z.filled = True
                self.event(c, "FVG_FILL", f"{z.direction} FVG mitigated")
            if z.direction == "BULLISH" and c["close"] < z.low:
                z.invalidated = True
                self.event(c, "IFVG", "Bullish FVG invalidated; bearish IFVG condition", "warning")
            elif z.direction == "BEARISH" and c["close"] > z.high:
                z.invalidated = True
                self.event(c, "IFVG", "Bearish FVG invalidated; bullish IFVG condition", "warning")

        # Confirmed pivot: middle candle of a five-candle window.
        if n >= 5:
            w = s.candles[-5:]
            p = w[2]
            if p["high"] == max(x["high"] for x in w):
                s.pivot_high = p["high"]
            if p["low"] == min(x["low"] for x in w):
                s.pivot_low = p["low"]

        direction = None
        if s.pivot_high is not None and c["close"] > s.pivot_high:
            direction = "LONG"
            self.event(c, "BOS", "Bullish break of structure confirmed", "success")
            s.pivot_high = None
        elif s.pivot_low is not None and c["close"] < s.pivot_low:
            direction = "SHORT"
            self.event(c, "BOS", "Bearish break of structure confirmed", "warning")
            s.pivot_low = None

        t = s.trade
        if t:
            if t["side"] == "LONG":
                if c["low"] <= t["stop_loss"]:
                    t["status"] = "SL_HIT"
                    self.event(c, "TRADE_EXIT", "Paper simulation stop-loss reached", "danger")
                elif c["high"] >= t["take_profit"]:
                    t["status"] = "TP_HIT"
                    self.event(c, "TRADE_EXIT", "Paper simulation take-profit reached", "success")
            else:
                if c["high"] >= t["stop_loss"]:
                    t["status"] = "SL_HIT"
                    self.event(c, "TRADE_EXIT", "Paper simulation stop-loss reached", "danger")
                elif c["low"] <= t["take_profit"]:
                    t["status"] = "TP_HIT"
                    self.event(c, "TRADE_EXIT", "Paper simulation take-profit reached", "success")

            if t["status"] == "ACTIVE":
                wanted = "BULLISH" if t["side"] == "LONG" else "BEARISH"
                filled = [z for z in s.zones if z.filled and not z.invalidated and z.direction == wanted]
                if filled:
                    z = filled[-1]
                    if t["side"] == "LONG" and t["stop_loss"] < z.low < c["close"]:
                        t["stop_loss"] = z.low
                        self.event(c, "SL_UPDATE", f"Simulated trailing SL moved to {z.low:.2f}", "warning")
                    elif t["side"] == "SHORT" and c["close"] < z.high < t["stop_loss"]:
                        t["stop_loss"] = z.high
                        self.event(c, "SL_UPDATE", f"Simulated trailing SL moved to {z.high:.2f}", "warning")
            if t["status"] != "ACTIVE":
                s.trade = None

        if s.trade is None and direction:
            wanted = "BULLISH" if direction == "LONG" else "BEARISH"
            fresh = [z for z in s.zones if z.direction == wanted and not z.filled and not z.invalidated]
            if fresh:
                z = fresh[-1]
                entry = c["close"]
                if direction == "LONG":
                    sl = min(z.low, c["low"])
                    risk = entry - sl
                    if risk > 0:
                        s.trade = {"side": direction, "entry": entry, "stop_loss": sl,
                                   "take_profit": entry + 2*risk, "status": "ACTIVE",
                                   "reason": "BOS + fresh bullish FVG (heuristic)"}
                        self.event(c, "PAPER_ENTRY", "Simulated LONG setup created", "success")
                else:
                    sl = max(z.high, c["high"])
                    risk = sl - entry
                    if risk > 0:
                        s.trade = {"side": direction, "entry": entry, "stop_loss": sl,
                                   "take_profit": entry - 2*risk, "status": "ACTIVE",
                                   "reason": "BOS + fresh bearish FVG (heuristic)"}
                        self.event(c, "PAPER_ENTRY", "Simulated SHORT setup created", "warning")

        return {
            "trade": s.trade,
            "events": s.events[-100:],
            "zones": [z.__dict__ for z in s.zones[-40:]],
            "candles": s.candles[-300:],
            "connection": "connected"
        }

strategy = SMCStrategy()
clients = set()
latest = {"trade": None, "events": [], "zones": [], "candles": [], "connection": "starting"}

async def broadcast(payload):
    dead = []
    for ws in list(clients):
        try:
            await ws.send_text(json.dumps(payload))
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)

async def market_feed():
    url = "wss://stream.binance.com:9443/ws/btcusdt@kline_5m"
    global latest
    while True:
        try:
            async with websockets.connect(url, ping_interval=20, close_timeout=5) as ws:
                latest["connection"] = "connected"
                await broadcast(latest)
                async for raw in ws:
                    msg = json.loads(raw)
                    k = msg.get("k", {})
                    if not k or not k.get("x"):
                        continue
                    candle = {
                        "time": int(k["t"] // 1000), "open": float(k["o"]),
                        "high": float(k["h"]), "low": float(k["l"]),
                        "close": float(k["c"]), "volume": float(k["v"])
                    }
                    latest = strategy.on_candle(candle)
                    await broadcast(latest)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            latest["connection"] = "reconnecting"
            latest["error"] = str(exc)[:180]
            await broadcast(latest)
            await asyncio.sleep(5)

@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(market_feed())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

app = FastAPI(title="BTC SMC Paper Dashboard", lifespan=lifespan)

PAGE = r"""
<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BTC SMC Intelligence</title>
<script src="https://unpkg.com/lightweight-charts@5.0.5/dist/lightweight-charts.standalone.production.js"></script>
<style>
*{box-sizing:border-box}body{margin:0;background:#070d18;color:#e5e7eb;font-family:system-ui,Arial}
.shell{max-width:1500px;margin:auto;padding:18px}.top{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
.eyebrow{font-size:11px;letter-spacing:2px;color:#60a5fa;font-weight:700}h1{font-size:25px;margin:5px 0}p,small{color:#94a3b8}.status,.tag{font-size:11px;border:1px solid #263247;padding:8px 10px;border-radius:20px;color:#fbbf24}
.status.on{color:#4ade80;border-color:#166534}.metrics{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin-bottom:12px}
.metric,.panel{background:#0d1728;border:1px solid #1e2a3d;border-radius:12px}.metric{padding:13px;min-width:0}.metric span{display:block;color:#94a3b8;font-size:10px;margin-bottom:7px}.metric strong{font-size:14px;overflow-wrap:anywhere}
.layout{display:grid;grid-template-columns:minmax(0,2fr) minmax(260px,1fr);gap:12px}.panel{padding:14px;min-width:0}.head{display:flex;justify-content:space-between;gap:8px;align-items:center;margin-bottom:10px}.head h2{font-size:15px;margin:0}.chart{height:470px}.events{max-height:530px;overflow:auto}.event{padding:10px;border:1px solid #263247;border-left:3px solid #60a5fa;border-radius:8px;margin-bottom:8px}.event.warning{border-left-color:#f59e0b}.event.danger{border-left-color:#ef4444}.event.success{border-left-color:#22c55e}.event b{font-size:11px}.event p{font-size:12px;margin:6px 0 0}.trade{margin-top:12px}.green{color:#4ade80}.red{color:#f87171}.details{display:flex;gap:18px;flex-wrap:wrap;font-size:13px}footer{padding:16px 2px;color:#64748b;font-size:11px}
@media(max-width:850px){.layout{grid-template-columns:1fr}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.chart{height:360px}.shell{padding:12px}}
</style></head><body><main class="shell">
<header class="top"><div><div class="eyebrow">PAPER SIMULATION ONLY</div><h1>BTC SMC Intelligence</h1><p>BTC/USDT · 5-minute · Public market data</p></div><div id="status" class="status">● CONNECTING</div></header>
<section class="metrics">
<div class="metric"><span>MODE</span><strong>SIMULATION ONLY</strong></div>
<div class="metric"><span>ACTIVE SETUP</span><strong id="side">WAITING</strong></div>
<div class="metric"><span>ENTRY</span><strong id="entry">—</strong></div>
<div class="metric"><span>STOP LOSS</span><strong id="sl" class="red">—</strong></div>
<div class="metric"><span>TAKE PROFIT</span><strong id="tp" class="green">—</strong></div>
</section>
<section class="layout"><div class="panel"><div class="head"><div><h2>BTC/USDT Chart</h2><small>Closed 5-minute candles</small></div><span class="tag">LIVE CHART</span></div><div id="chart" class="chart"></div></div>
<aside class="panel"><div class="head"><div><h2>Announcements</h2><small>Strategy events</small></div><span id="count" class="tag">0 EVENTS</span></div><div id="events" class="events"><p>Waiting for market data…</p></div></aside></section>
<section class="panel trade"><div class="head"><div><h2>Trade Monitor</h2><small>One active simulated setup</small></div><span class="tag">PAPER ONLY</span></div><div id="trade" class="details">No active simulated setup.</div></section>
<footer>Educational research prototype. Not financial advice. No real orders or exchange keys. Strategy heuristics are unvalidated and may be inaccurate.</footer>
</main>
<script>
const chartEl=document.getElementById('chart');
const chart=LightweightCharts.createChart(chartEl,{layout:{background:{color:'#0b1220'},textColor:'#cbd5e1'},grid:{vertLines:{color:'#172033'},horzLines:{color:'#172033'}},width:chartEl.clientWidth,height:470,timeScale:{timeVisible:true},rightPriceScale:{borderColor:'#263247'}});
const candles=chart.addSeries(LightweightCharts.CandlestickSeries,{upColor:'#16a34a',downColor:'#ef4444',borderVisible:false,wickUpColor:'#16a34a',wickDownColor:'#ef4444'});
new ResizeObserver(()=>chart.applyOptions({width:chartEl.clientWidth})).observe(chartEl);
const statusEl=document.getElementById('status');
function render(d){
 if(d.connection==='connected'){statusEl.textContent='● LIVE DATA CONNECTED';statusEl.className='status on'}
 else{statusEl.textContent='● RECONNECTING';statusEl.className='status'}
 if(d.candles?.length){candles.setData(d.candles.map(x=>({time:x.time,open:x.open,high:x.high,low:x.low,close:x.close})));chart.timeScale().fitContent()}
 const t=d.trade;document.getElementById('side').textContent=t?.side||'WAITING';
 document.getElementById('entry').textContent=t?Number(t.entry).toFixed(2):'—';
 document.getElementById('sl').textContent=t?Number(t.stop_loss).toFixed(2):'—';
 document.getElementById('tp').textContent=t?Number(t.take_profit).toFixed(2):'—';
 document.getElementById('trade').textContent=t?`${t.side} · Entry ${Number(t.entry).toFixed(2)} · SL ${Number(t.stop_loss).toFixed(2)} · TP ${Number(t.take_profit).toFixed(2)} · ${t.reason}`:'No active simulated setup. Monitoring market structure.';
 const ev=(d.events||[]).slice().reverse();document.getElementById('count').textContent=ev.length+' EVENTS';
 document.getElementById('events').innerHTML=ev.length?ev.map(e=>`<div class="event ${e.level||''}"><b>${e.kind}</b><small style="float:right">${new Date(e.time*1000).toLocaleTimeString()}</small><p>${String(e.message).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}</p></div>`).join(''):'<p>No strategy events yet.</p>';
}
const scheme=location.protocol==='https:'?'wss':'ws';
let socket;
function connect(){socket=new WebSocket(`${scheme}://${location.host}/ws`);socket.onmessage=e=>{try{render(JSON.parse(e.data))}catch(err){console.error(err)}};socket.onclose=()=>{statusEl.textContent='● RECONNECTING';statusEl.className='status';setTimeout(connect,4000)};socket.onerror=()=>socket.close()}
connect();
</script></body></html>
"""

@app.get("/", response_class=HTMLResponse)
async def home():
    return HTMLResponse(PAGE)

@app.get("/health")
async def health():
    return {"ok": True, "mode": "paper-only"}

@app.get("/api/state")
async def get_state():
    return latest

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    await ws.send_text(json.dumps(latest))
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        clients.discard(ws)
