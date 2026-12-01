import asyncio
import json
import urllib.request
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
    fill_status: str = "UNFILLED"

@dataclass
class State:
    candles: list = field(default_factory=list)
    zones: list = field(default_factory=list)
    events: list = field(default_factory=list)
    trade: Optional[dict] = None
    pivot_high: Optional[float] = None
    pivot_low: Optional[float] = None
    structure_bias: Optional[str] = None
    last_analysis_time: Optional[int] = None
    realized_pnl: float = 0.0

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
            overlaps = c["low"] <= z.high and c["high"] >= z.low
            if overlaps and z.fill_status == "UNFILLED":
                z.fill_status = "PARTIAL"
                self.event(c, "FVG_PARTIAL", f"{z.direction} FVG partially filled; remaining zone {z.low:.2f}–{z.high:.2f}", "warning")
            fully_filled = (z.direction == "BULLISH" and c["low"] <= z.low) or (z.direction == "BEARISH" and c["high"] >= z.high)
            if fully_filled and not z.filled:
                z.filled = True
                z.fill_status = "FILLED"
                self.event(c, "FVG_FILLED", f"{z.direction} FVG fully filled", "success")
            if z.direction == "BULLISH" and c["close"] < z.low:
                z.invalidated = True
                self.event(c, "IFVG", "Bullish FVG invalidated by candle close below zone; bearish IFVG condition", "warning")
                if s.trade and s.trade.get("status") == "ACTIVE" and s.trade.get("side") == "LONG":
                    t = s.trade
                    t["status"] = "IFVG_EXIT"
                    t["exit_price"] = c["close"]
                    t["pnl"] = c["close"] - t["entry"]
                    s.realized_pnl += t["pnl"]
                    self.event(c, "TRADE_EXIT", f"Paper LONG closed on opposing IFVG condition; simulated P&L {t['pnl']:+.2f} USDT", "danger")
            elif z.direction == "BEARISH" and c["close"] > z.high:
                z.invalidated = True
                self.event(c, "IFVG", "Bearish FVG invalidated by candle close above zone; bullish IFVG condition", "warning")
                if s.trade and s.trade.get("status") == "ACTIVE" and s.trade.get("side") == "SHORT":
                    t = s.trade
                    t["status"] = "IFVG_EXIT"
                    t["exit_price"] = c["close"]
                    t["pnl"] = t["entry"] - c["close"]
                    s.realized_pnl += t["pnl"]
                    self.event(c, "TRADE_EXIT", f"Paper SHORT closed on opposing IFVG condition; simulated P&L {t['pnl']:+.2f} USDT", "danger")

        # Confirmed pivot: middle candle of a five-candle window.
        if n >= 5:
            w = s.candles[-5:]
            p = w[2]
            if p["high"] == max(x["high"] for x in w):
                s.pivot_high = p["high"]
            if p["low"] == min(x["low"] for x in w):
                s.pivot_low = p["low"]

        direction = None
        # Wick-through and close-back-inside is a simplified liquidity-sweep heuristic.
        if s.pivot_high is not None and c["high"] > s.pivot_high and c["close"] < s.pivot_high:
            self.event(c, "LIQUIDITY_SWEEP", f"Potential buy-side liquidity sweep near {s.pivot_high:.2f}", "warning")
        if s.pivot_low is not None and c["low"] < s.pivot_low and c["close"] > s.pivot_low:
            self.event(c, "LIQUIDITY_SWEEP", f"Potential sell-side liquidity sweep near {s.pivot_low:.2f}", "warning")
        if s.pivot_high is not None and c["close"] > s.pivot_high:
            direction = "LONG"
            if s.structure_bias == "SHORT":
                self.event(c, "CHOCH", "Potential bullish change of character confirmed by close above swing high", "success")
            else:
                self.event(c, "BOS", "Bullish break of structure confirmed", "success")
            s.structure_bias = "LONG"
            s.pivot_high = None
        elif s.pivot_low is not None and c["close"] < s.pivot_low:
            direction = "SHORT"
            if s.structure_bias == "LONG":
                self.event(c, "CHOCH", "Potential bearish change of character confirmed by close below swing low", "warning")
            else:
                self.event(c, "BOS", "Bearish break of structure confirmed", "warning")
            s.structure_bias = "SHORT"
            s.pivot_low = None

        t = s.trade
        if t:
            if t["side"] == "LONG":
                if c["low"] <= t["stop_loss"]:
                    t["status"] = "SL_HIT"
                    t["exit_price"] = t["stop_loss"]
                    t["pnl"] = t["exit_price"] - t["entry"]
                    s.realized_pnl += t["pnl"]
                    self.event(c, "TRADE_EXIT", f"Paper simulation stop-loss reached; simulated P&L {t['pnl']:+.2f} USDT", "danger")
                elif c["high"] >= t["take_profit"]:
                    t["status"] = "TP_HIT"
                    t["exit_price"] = t["take_profit"]
                    t["pnl"] = t["exit_price"] - t["entry"]
                    s.realized_pnl += t["pnl"]
                    self.event(c, "TRADE_EXIT", f"Paper simulation take-profit reached; simulated P&L {t['pnl']:+.2f} USDT", "success")
            else:
                if c["high"] >= t["stop_loss"]:
                    t["status"] = "SL_HIT"
                    t["exit_price"] = t["stop_loss"]
                    t["pnl"] = t["entry"] - t["exit_price"]
                    s.realized_pnl += t["pnl"]
                    self.event(c, "TRADE_EXIT", f"Paper simulation stop-loss reached; simulated P&L {t['pnl']:+.2f} USDT", "danger")
                elif c["low"] <= t["take_profit"]:
                    t["status"] = "TP_HIT"
                    t["exit_price"] = t["take_profit"]
                    t["pnl"] = t["entry"] - t["exit_price"]
                    s.realized_pnl += t["pnl"]
                    self.event(c, "TRADE_EXIT", f"Paper simulation take-profit reached; simulated P&L {t['pnl']:+.2f} USDT", "success")

            if t["status"] == "ACTIVE":
                wanted = "BULLISH" if t["side"] == "LONG" else "BEARISH"
                fresh = [z for z in s.zones if not z.filled and not z.invalidated and z.direction == wanted and z.created_at == c["time"]]
                if fresh:
                    z = fresh[-1]
                    # One stop only: trail just beyond the newest same-direction FVG.
                    if t["side"] == "LONG" and t["stop_loss"] < z.low < c["close"]:
                        t["stop_loss"] = z.low
                        self.event(c, "SL_UPDATE", f"Single simulated SL moved below the new bullish FVG edge to {z.low:.2f}", "warning")
                    elif t["side"] == "SHORT" and c["close"] < z.high < t["stop_loss"]:
                        t["stop_loss"] = z.high
                        self.event(c, "SL_UPDATE", f"Single simulated SL moved above the new bearish FVG edge to {z.high:.2f}", "warning")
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

        s.last_analysis_time = c["time"]
        return {
            "trade": s.trade,
            "realized_pnl": s.realized_pnl,
            "events": s.events[-100:],
            "zones": [z.__dict__ for z in s.zones[-40:]],
            "candles": s.candles[-300:],
            "connection": "connected"
        }

strategy = SMCStrategy()
clients = set()
latest = {"trade": None, "events": [], "zones": [], "candles": [], "connection": "starting", "realized_pnl": 0.0}

async def broadcast(payload):
    dead = []
    for ws in list(clients):
        try:
            await ws.send_text(json.dumps(payload))
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)



def fetch_history():
    url = "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=5m&limit=300"
    req = urllib.request.Request(url, headers={"User-Agent": "BTC-SMC-Paper-Dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=12) as response:
        rows = json.loads(response.read().decode("utf-8"))
    return [{
        "time": int(row[0] // 1000), "open": float(row[1]),
        "high": float(row[2]), "low": float(row[3]),
        "close": float(row[4]), "volume": float(row[5])
    } for row in rows if int(row[0]) + 300000 <= int(__import__("time").time() * 1000)]

async def market_feed():
    # Public Spot market-data endpoints; no API key and no account/order access.
    # Try Binance's market-data-only host first, then the standard Spot endpoint.
    urls = [
        "wss://data-stream.binance.vision:443/ws/btcusdt@kline_5m",
        "wss://stream.binance.com:443/ws/btcusdt@kline_5m",
    ]
    global latest
    try:
        history = await asyncio.to_thread(fetch_history)
        for candle in history:
            latest = strategy.on_candle(candle)
        latest["connection"] = "history-loaded"
        latest["history_count"] = len(history)
        await broadcast(latest)
    except Exception as exc:
        latest["history_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        await broadcast(latest)
    while True:
        connected = False
        for url in urls:
            try:
                latest["connection"] = "connecting"
                latest.pop("error", None)
                await broadcast(latest)
                async with websockets.connect(
                    url, ping_interval=20, close_timeout=5, open_timeout=15
                ) as ws:
                    connected = True
                    latest["connection"] = "connected"
                    latest["source"] = "Binance public Spot market data"
                    latest.pop("error", None)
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
                latest["error"] = f"{url.split('/')[2]}: {type(exc).__name__}: {str(exc)[:140]}"
                await broadcast(latest)
        if not connected or latest.get("connection") != "connected":
            await asyncio.sleep(8)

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
.layout{display:grid;grid-template-columns:minmax(0,2fr) minmax(260px,1fr);gap:12px}.panel{padding:14px;min-width:0}.head{display:flex;justify-content:space-between;gap:8px;align-items:center;margin-bottom:10px}.head h2{font-size:15px;margin:0}.chart{height:360px}.analyze{background:#1d4ed8;color:white;border:0;border-radius:9px;padding:11px 15px;font-weight:700;cursor:pointer}.analyze:disabled{opacity:.55}.tv-wrap{height:470px;border-radius:8px;overflow:hidden;background:#0b1220}.tv-wrap iframe{width:100%;height:100%;border:0}.riskbar{margin-top:12px}.riskbar>span{font-size:10px;color:#94a3b8;font-weight:700}.risktrack{height:12px;display:flex;border-radius:8px;overflow:hidden;background:#263247;margin:7px 0}.riskred{background:#dc2626;width:0%}.riskgreen{background:#16a34a;width:0%}.fvglist{font-size:12px;color:#cbd5e1;margin-top:10px;line-height:1.7}.events{max-height:530px;overflow:auto}.event{padding:10px;border:1px solid #263247;border-left:3px solid #60a5fa;border-radius:8px;margin-bottom:8px}.event.warning{border-left-color:#f59e0b}.event.danger{border-left-color:#ef4444}.event.success{border-left-color:#22c55e}.event b{font-size:11px}.event p{font-size:12px;margin:6px 0 0}.trade{margin-top:12px}.green{color:#4ade80}.red{color:#f87171}.details{display:flex;gap:18px;flex-wrap:wrap;font-size:13px}footer{padding:16px 2px;color:#64748b;font-size:11px}
@media(max-width:850px){.layout{grid-template-columns:1fr}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.chart{height:320px}.tv-wrap{height:230px}.shell{padding:12px}}
</style></head><body><main class="shell">
<header class="top"><div><div class="eyebrow">PAPER SIMULATION ONLY</div><h1>BTC SMC Intelligence</h1><p>BTC/USDT · 5-minute · Public market data</p></div><div id="status" class="status">● CONNECTING</div></header>
<section class="metrics">
<div class="metric"><span>MODE</span><strong>SIMULATION ONLY</strong></div>
<div class="metric"><span>ACTIVE SETUP</span><strong id="side">WAITING</strong></div>
<div class="metric"><span>ENTRY</span><strong id="entry">—</strong></div>
<div class="metric"><span>STOP LOSS</span><strong id="sl" class="red">—</strong></div>
<div class="metric"><span>TAKE PROFIT</span><strong id="tp" class="green">—</strong></div>
<div class="metric"><span>SIMULATED CLOSED P&L (USDT)</span><strong id="pnl">0.00</strong></div>
</section>
<section class="layout"><div class="panel"><div class="head"><div><h2>BTC/USDT Chart</h2><small>Closed 5-minute candles</small></div><span class="tag">LIVE CHART</span></div><div class="head"><button id="analyzeBtn" class="analyze">⚡ QUICK ANALYZE</button><a class="tag" target="_blank" rel="noopener" href="https://www.tradingview.com/chart/?symbol=BINANCE%3ABTCUSDT">OPEN TRADINGVIEW</a></div><div id="smcChart" class="chart"></div><small>SMC overlay chart · closed 5-minute candles · FVG zones and single SL/TP lines</small><div class="tv-wrap" style="height:230px;margin-top:12px"><iframe title="TradingView BTC USDT 5 minute chart" src="https://www.tradingview.com/widgetembed/?frameElementId=tradingview_chart&symbol=BINANCE%3ABTCUSDT&interval=5&hidesidetoolbar=1&symboledit=0&saveimage=0&toolbarbg=%230d1728&theme=dark&style=1&timezone=Etc%2FUTC&withdateranges=1&hideideas=1&locale=en" allowtransparency="true" frameborder="0" scrolling="no"></iframe></div><div class="riskbar"><span>TRADE ZONES</span><div class="risktrack"><div id="riskred" class="riskred"></div><div id="riskgreen" class="riskgreen"></div></div><small id="risklabel">Red = SL risk · Green = TP target · waiting for paper setup</small></div><div class="fvglist" id="fvglist">FVG zones will appear when market data connects.</div></div>
<aside class="panel"><div class="head"><div><h2>Announcements</h2><small>Strategy events</small></div><span id="count" class="tag">0 EVENTS</span></div><div id="events" class="events"><p>Waiting for market data…</p></div></aside></section>
<section class="panel trade"><div class="head"><div><h2>Trade Monitor</h2><small>One active simulated setup</small></div><span class="tag">PAPER ONLY</span></div><div id="trade" class="details">No active simulated setup.</div></section>
<footer>Educational research prototype. Not financial advice. No real orders or exchange keys. Quick Analyze rescans loaded closed candles. SMC rules are simplified and unvalidated; P&L is illustrative only.</footer>
</main>
<script>
const statusEl=document.getElementById('status');
let smcChart=null, candleSeries=null, activeLines=[], markerPrimitive=null;
function initChart(){
 const el=document.getElementById('smcChart');
 if(!window.LightweightCharts){el.textContent='Chart library unavailable';return}
 smcChart=LightweightCharts.createChart(el,{width:el.clientWidth,height:360,layout:{background:{color:'#0d1728'},textColor:'#cbd5e1'},grid:{vertLines:{color:'#1e2a3d'},horzLines:{color:'#1e2a3d'}},timeScale:{timeVisible:true,secondsVisible:false},rightPriceScale:{borderColor:'#263247'}});
 candleSeries=smcChart.addSeries(LightweightCharts.CandlestickSeries,{upColor:'#22c55e',downColor:'#ef4444',borderVisible:false,wickUpColor:'#22c55e',wickDownColor:'#ef4444'});
 window.addEventListener('resize',()=>smcChart.applyOptions({width:el.clientWidth}));
}
function drawChart(d){
 if(!candleSeries)return;
 const candles=d.candles||[]; if(!candles.length)return;
 candleSeries.setData(candles.map(c=>({time:c.time,open:c.open,high:c.high,low:c.low,close:c.close})));
 if(LightweightCharts.createSeriesMarkers){
  const marks=(d.events||[]).filter(e=>['BOS','CHOCH','LIQUIDITY_SWEEP','FVG','IFVG','PAPER_ENTRY','TRADE_EXIT'].includes(e.kind)).slice(-50).map(e=>({
   time:e.time,position:(e.kind==='PAPER_ENTRY'||e.kind==='BOS'||e.kind==='CHOCH')?'aboveBar':'belowBar',
   color:(e.kind==='IFVG'||e.kind==='TRADE_EXIT')?'#ef4444':(e.kind==='FVG'?'#22c55e':'#f59e0b'),
   shape:(e.kind==='PAPER_ENTRY'||e.kind==='BOS'||e.kind==='CHOCH')?'arrowUp':'circle',
   text:e.kind
  })).filter(m=>candles.some(c=>c.time===m.time));
  if(markerPrimitive){markerPrimitive.setMarkers(marks)}else{markerPrimitive=LightweightCharts.createSeriesMarkers(candleSeries,marks)}
 }
 activeLines.forEach(x=>{try{candleSeries.removePriceLine(x)}catch(e){}});activeLines=[];
 (d.zones||[]).slice(-8).forEach(z=>{
  const col=z.invalidated?'#f59e0b':(z.direction==='BULLISH'?'#16a34a':'#dc2626');
  activeLines.push(candleSeries.createPriceLine({price:z.low,color:col,lineWidth:1,lineStyle:2,axisLabelVisible:false,title:z.direction+' FVG'}));
  activeLines.push(candleSeries.createPriceLine({price:z.high,color:col,lineWidth:1,lineStyle:2,axisLabelVisible:false,title:z.fill_status||'FVG'}));
 });
 const t=d.trade;if(t){
  activeLines.push(candleSeries.createPriceLine({price:t.entry,color:'#60a5fa',lineWidth:2,lineStyle:2,axisLabelVisible:true,title:'ENTRY'}));
  activeLines.push(candleSeries.createPriceLine({price:t.stop_loss,color:'#ef4444',lineWidth:2,axisLabelVisible:true,title:'SL'}));
  activeLines.push(candleSeries.createPriceLine({price:t.take_profit,color:'#22c55e',lineWidth:2,axisLabelVisible:true,title:'TP'}));
 }
 smcChart.timeScale().fitContent();
}
initChart();
function render(d){
 drawChart(d);
 document.getElementById('pnl').textContent=Number(d.realized_pnl||0).toFixed(2);
 if(d.connection==='connected'){statusEl.textContent='● LIVE DATA CONNECTED';statusEl.className='status on'}
 else{statusEl.textContent='● RECONNECTING';statusEl.className='status'}
 const t=d.trade;document.getElementById('side').textContent=t?.side||'WAITING';
 document.getElementById('entry').textContent=t?Number(t.entry).toFixed(2):'—';
 document.getElementById('sl').textContent=t?Number(t.stop_loss).toFixed(2):'—';
 document.getElementById('tp').textContent=t?Number(t.take_profit).toFixed(2):'—';
 document.getElementById('trade').textContent=t?`${t.side} · Entry ${Number(t.entry).toFixed(2)} · SL ${Number(t.stop_loss).toFixed(2)} · TP ${Number(t.take_profit).toFixed(2)} · ${t.reason}`:'No active simulated setup. Monitoring market structure.';
 const zones=(d.zones||[]).slice(-8).reverse();document.getElementById('fvglist').innerHTML=zones.length?'<b>Recent FVG zones</b><br>'+zones.map(z=>`${z.direction} · ${Number(z.low).toFixed(2)}–${Number(z.high).toFixed(2)} · ${z.invalidated?'INVALIDATED':(z.fill_status|| (z.filled?'FILLED':'UNFILLED'))}`).join('<br>'):'No FVG zones yet.';
 const rr=document.getElementById('riskred'),rg=document.getElementById('riskgreen'); if(t){const risk=Math.abs(t.entry-t.stop_loss),reward=Math.abs(t.take_profit-t.entry),sum=risk+reward;rr.style.width=(risk/sum*100)+'%';rg.style.width=(reward/sum*100)+'%';document.getElementById('risklabel').textContent='Red = single SL risk · Green = single TP target';}else{rr.style.width='0%';rg.style.width='0%';document.getElementById('risklabel').textContent='Red = SL risk · Green = TP target · waiting for paper setup';}
 const ev=(d.events||[]).slice().reverse();document.getElementById('count').textContent=ev.length+' EVENTS';
 document.getElementById('events').innerHTML=ev.length?ev.map(e=>`<div class="event ${e.level||''}"><b>${e.kind}</b><small style="float:right">${new Date(e.time*1000).toLocaleTimeString()}</small><p>${String(e.message).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}</p></div>`).join(''):'<p>No strategy events yet.</p>';
}
const scheme=location.protocol==='https:'?'wss':'ws';
let socket;
function connect(){socket=new WebSocket(`${scheme}://${location.host}/ws`);socket.onmessage=e=>{try{render(JSON.parse(e.data))}catch(err){console.error(err)}};socket.onclose=()=>{statusEl.textContent='● RECONNECTING';statusEl.className='status';setTimeout(connect,4000)};socket.onerror=()=>socket.close()}
connect();
document.getElementById('analyzeBtn').addEventListener('click',async()=>{
 const b=document.getElementById('analyzeBtn');b.disabled=true;b.textContent='ANALYZING…';
 try{const r=await fetch('/api/analyze',{method:'POST'});const j=await r.json();if(j.state)render(j.state);if(!j.ok)alert(j.message||'No candles loaded yet.');}
 catch(e){alert('Analysis request failed: '+e.message)}
 finally{b.disabled=false;b.textContent='⚡ QUICK ANALYZE'}
});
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

@app.post("/api/analyze")
async def analyze_now():
    # Rebuild the heuristic state from the most recent closed candles on every manual scan.
    global latest
    candles = list(strategy.s.candles)
    if not candles:
        return {"ok": False, "message": "No candle history loaded yet.", "state": latest}
    replay = SMCStrategy()
    for candle in candles:
        replay.on_candle(candle)
    strategy.s = replay.s
    last = candles[-1]
    strategy.event(last, "MANUAL_ANALYSIS", f"Quick scan complete: {len(candles)} closed 5-minute candles re-analysed. Detected {len(strategy.s.zones)} FVG zones; a paper setup is shown only if the simplified BOS + FVG rules qualify.", "success")
    latest = {
        "trade": strategy.s.trade,
        "events": strategy.s.events[-100:],
        "zones": [z.__dict__ for z in strategy.s.zones[-40:]],
        "candles": strategy.s.candles[-300:],
        "realized_pnl": strategy.s.realized_pnl,
        "connection": latest.get("connection", "unknown")
    }
    await broadcast(latest)
    return {"ok": True, "message": "Historical candle scan completed.", "state": latest}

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
