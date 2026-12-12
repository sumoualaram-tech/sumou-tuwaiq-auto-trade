import json
import os
import random
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATE_FILE = BASE_DIR / "state.json"
NY_TZ = ZoneInfo("America/New_York")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

app = FastAPI(title="SUMOU TUWAIQ AUTO TRADE // SMU|BOOM ENGINE")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def default_state() -> dict:
    return {
        "is_running": True,
        "market_test_override": False,
        "starting_capital": 50000.0,
        "total_net_profit": 18420.50,
        "total_orders": 418,
        "win_count": 331,
        "size_pct": None,
        "fixed_amount": None,
        "username": "",
        "uptime_seconds": (18 * 86400) + (14 * 3600) + (32 * 60) + 19,
        "verdicts": [
            {"company": "NVIDIA Corp.", "ticker": "NVDA", "type": "TP", "entry": "134.20", "exit": "140.80", "pnlDollar": "+$2,460.00", "profitPct": "+4.92%", "isWin": True, "color": "#00ff88"},
            {"company": "Tesla Inc.", "ticker": "TSLA", "type": "TP", "entry": "248.50", "exit": "256.90", "pnlDollar": "+$1,690.00", "profitPct": "+3.38%", "isWin": True, "color": "#00d8ff"},
            {"company": "Super Micro Comp.", "ticker": "SMCI", "type": "TP", "entry": "44.10", "exit": "47.90", "pnlDollar": "+$3,120.00", "profitPct": "+8.62%", "isWin": True, "color": "#f5b041"},
            {"company": "Apple Inc.", "ticker": "AAPL", "type": "TP", "entry": "229.15", "exit": "234.50", "pnlDollar": "+$1,165.00", "profitPct": "+2.33%", "isWin": True, "color": "#00ff88"},
            {"company": "Palantir Tech.", "ticker": "PLTR", "type": "TP", "entry": "63.80", "exit": "66.45", "pnlDollar": "+$1,380.00", "profitPct": "+4.15%", "isWin": True, "color": "#f5b041"},
            {"company": "Meta Platforms", "ticker": "META", "type": "TP", "entry": "582.00", "exit": "598.40", "pnlDollar": "+$1,940.00", "profitPct": "+2.82%", "isWin": True, "color": "#00ff88"},
            {"company": "Adv. Micro Devices", "ticker": "AMD", "type": "SL", "entry": "142.30", "exit": "140.70", "pnlDollar": "-$560.00", "profitPct": "-1.12%", "isWin": False, "color": "#ff3b5c"},
        ],
        "positions": [
            {"company": "NVIDIA Corp.", "ticker": "NVDA", "entry": 134.20, "tp1": 138.00, "tp2": 141.50, "tp3": 145.00, "sl": 131.50, "allocated": 5000.0, "targets": [True, True, False], "openDollar": "+$246.00", "profitPct": "+4.92%", "isWin": True, "color": "#00ff88"},
            {"company": "Tesla Inc.", "ticker": "TSLA", "entry": 248.50, "tp1": 254.00, "tp2": 260.00, "tp3": 266.00, "sl": 243.00, "allocated": 5000.0, "targets": [True, False, False], "openDollar": "+$169.00", "profitPct": "+3.38%", "isWin": True, "color": "#00d8ff"},
            {"company": "Palantir Tech.", "ticker": "PLTR", "entry": 63.80, "tp1": 65.50, "tp2": 67.50, "tp3": 70.00, "sl": 62.10, "allocated": 5000.0, "targets": [True, True, False], "openDollar": "+$207.50", "profitPct": "+4.15%", "isWin": True, "color": "#f5b041"},
            {"company": "Coinbase Global", "ticker": "COIN", "entry": 280.00, "tp1": 289.00, "tp2": 298.00, "tp3": 308.00, "sl": 274.00, "allocated": 5000.0, "targets": [True, False, False], "openDollar": "+$187.00", "profitPct": "+3.74%", "isWin": True, "color": "#00ff88"},
            {"company": "Microsoft Corp.", "ticker": "MSFT", "entry": 425.00, "tp1": 432.00, "tp2": 440.00, "tp3": 448.00, "sl": 419.00, "allocated": 5000.0, "targets": [False, False, False], "openDollar": "+$64.00", "profitPct": "+1.28%", "isWin": True, "color": "#00d8ff"},
            {"company": "Amazon.com Inc.", "ticker": "AMZN", "entry": 205.00, "tp1": 210.00, "tp2": 215.00, "tp3": 220.00, "sl": 201.00, "allocated": 5000.0, "targets": [True, False, False], "openDollar": "+$107.00", "profitPct": "+2.14%", "isWin": True, "color": "#f5b041"},
        ],
        "logs": [
            {"ts": "INIT", "color": "#00ff88", "text": "[BACKEND] SUMOU TUWAIQ FASTAPI ENGINE ONLINE · US 23H SCHEDULE ACTIVE"},
            {"ts": "INIT", "color": "#f5b041", "text": "[WEBHOOK] READY AT /webhook/smuboom · CAPITAL RECYCLING ENABLED"},
        ],
    }


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    st = default_state()
    save_state(st)
    return st


def save_state(st: dict) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


state = load_state()


def fmt_money(val: float) -> str:
    return f"{val:,.2f}"


def add_log(color: str, text: str) -> None:
    ts = datetime.now(NY_TZ).strftime("%H:%M:%S")
    state["logs"].append({"ts": ts, "color": color, "text": text})
    state["logs"] = state["logs"][-60:]


def get_market_status(st: dict) -> dict:
    now_ny = datetime.now(NY_TZ)
    weekday_idx = now_ny.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    is_weekend = weekday_idx >= 5
    is_daily_break = now_ny.hour == 17  # 17:00 - 18:00 ET
    naturally_open = (not is_weekend) and (not is_daily_break)
    is_open = naturally_open or bool(st.get("market_test_override", False))

    if naturally_open:
        label = "OPEN (23H)"
    elif st.get("market_test_override", False):
        label = "TEST OVERRIDE"
    elif is_weekend:
        label = "CLOSED (WEEKEND)"
    else:
        label = "CLOSED (17-18 ET)"

    return {
        "naturally_open": naturally_open,
        "is_open": is_open,
        "label": label,
        "et_clock": now_ny.strftime("%H:%M:%S ET (%a)").upper(),
    }


def get_capital_summary(st: dict) -> dict:
    current_cap = float(st["starting_capital"]) + float(st["total_net_profit"])
    allocated = sum(float(p.get("allocated", 0.0)) for p in st["positions"])
    available = max(0.0, current_cap - allocated)
    return {
        "current_capital": round(current_cap, 2),
        "allocated_capital": round(allocated, 2),
        "available_capital": round(available, 2),
    }


def compute_trade_size(st: dict) -> float:
    cap_info = get_capital_summary(st)
    current_cap = cap_info["current_capital"]
    fixed_amt = st.get("fixed_amount")
    size_pct = st.get("size_pct")
    if fixed_amt is not None and float(fixed_amt) > 0:
        return float(fixed_amt)
    if size_pct is not None and float(size_pct) > 0:
        return (current_cap * float(size_pct)) / 100.0
    return current_cap * 0.10


class TogglePayload(BaseModel):
    is_running: Optional[bool] = None
    market_test_override: Optional[bool] = None


class ConfigPayload(BaseModel):
    starting_capital: Optional[float] = None
    size_pct: Optional[float] = None
    fixed_amount: Optional[float] = None


class CredentialsPayload(BaseModel):
    username: str = ""
    password: str = ""


class WebhookPayload(BaseModel):
    action: str = "BUY"  # BUY, TP1, TP2, TP3, SL, TRAILING_STOP, CLOSE
    ticker: str
    company: Optional[str] = None
    price: float
    tp1: Optional[float] = None
    tp2: Optional[float] = None
    tp3: Optional[float] = None
    sl: Optional[float] = None
    trailing_stop: Optional[float] = None
    secret: Optional[str] = None


@app.get("/", response_class=HTMLResponse)
def serve_home():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="index.html not found")
    return FileResponse(index_path)


@app.get("/api/state")
def get_state():
    market = get_market_status(state)
    caps = get_capital_summary(state)
    return {
        **state,
        "market": market,
        **caps,
    }


@app.post("/api/toggle")
def toggle_engine(payload: TogglePayload):
    if payload.is_running is not None:
        state["is_running"] = payload.is_running
        add_log(
            "#00ff88" if state["is_running"] else "#ff3b5c",
            "[SYSTEM] AUTO-TRADE ENABLED (ON) — LISTENING FOR |SMU|BOOM| SIGNALS"
            if state["is_running"]
            else "[SYSTEM] AUTO-TRADE DISABLED (OFF) — NEW TRADES & PROFIT UPDATES FROZEN",
        )
    if payload.market_test_override is not None:
        state["market_test_override"] = payload.market_test_override
        add_log(
            "#f5b041",
            f"[SCHEDULE] TEST OVERRIDE {'ENABLED' if state['market_test_override'] else 'DISABLED'}",
        )
    save_state(state)
    return get_state()


@app.post("/api/config")
def update_config(payload: ConfigPayload):
    if payload.starting_capital is not None and payload.starting_capital >= 100:
        state["starting_capital"] = float(payload.starting_capital)
        caps = get_capital_summary(state)
        add_log(
            "#f5b041",
            f"[CAPITAL UPDATED] STARTING CAPITAL SET TO ${fmt_money(state['starting_capital'])} | CUMULATIVE EQUITY: ${fmt_money(caps['current_capital'])}",
        )
    if "size_pct" in payload.model_fields_set:
        state["size_pct"] = payload.size_pct if (payload.size_pct and payload.size_pct > 0) else None
    if "fixed_amount" in payload.model_fields_set:
        state["fixed_amount"] = payload.fixed_amount if (payload.fixed_amount and payload.fixed_amount > 0) else None
    save_state(state)
    return get_state()


@app.post("/api/credentials")
def set_credentials(payload: CredentialsPayload):
    user = payload.username.strip()
    if not user or not payload.password:
        raise HTTPException(status_code=400, detail="Username and password are required")
    state["username"] = user
    add_log("#00ff88", f'[AUTH] ACCOUNT CREDENTIALS LINKED FOR USER "{user}"')
    save_state(state)
    return {"status": "ok", "username": user}


def close_position_by_ticker(ticker: str, exit_price: float, reason: str, is_win_override: Optional[bool] = None) -> dict:
    idx = next((i for i, p in enumerate(state["positions"]) if p["ticker"].upper() == ticker.upper()), None)
    if idx is None:
        return {"closed": False, "message": f"No open position for {ticker}"}

    pos = state["positions"].pop(idx)
    entry = float(pos["entry"])
    allocated = float(pos["allocated"])
    pct_change = ((exit_price - entry) / entry) * 100.0 if entry > 0 else 0.0
    dollar_delta = (allocated * pct_change) / 100.0
    is_win = is_win_override if is_win_override is not None else (dollar_delta >= 0)

    state["total_orders"] += 1
    if is_win:
        state["win_count"] += 1
    state["total_net_profit"] += dollar_delta

    sign = "+" if dollar_delta >= 0 else "-"
    pnl_str = f"{sign}${fmt_money(abs(dollar_delta))}"
    pct_str = f"{'+' if pct_change >= 0 else ''}{pct_change:.2f}%"
    color = "#00ff88" if is_win else "#ff3b5c"

    state["verdicts"].insert(
        0,
        {
            "company": pos["company"],
            "ticker": pos["ticker"],
            "type": "TP" if is_win else "SL",
            "entry": f"{entry:.2f}",
            "exit": f"{exit_price:.2f}",
            "pnlDollar": pnl_str,
            "profitPct": pct_str,
            "isWin": is_win,
            "color": color,
        },
    )
    state["verdicts"] = state["verdicts"][:200]

    freed = allocated + dollar_delta
    add_log(
        color,
        f"[RECYCLED] {pos['ticker']} CLOSED ({reason}) @ ${exit_price:.2f} | P&L: {pnl_str} ({pct_str}) → ${fmt_money(freed)} FREED",
    )
    return {"closed": True, "pnl": dollar_delta, "pct": pct_change}


@app.post("/webhook/smuboom")
async def receive_smuboom_webhook(payload: WebhookPayload):
    if WEBHOOK_SECRET and payload.secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    market = get_market_status(state)
    if not state["is_running"]:
        add_log("#ff3b5c", f"[BLOCKED] AUTO-TRADE OFF — IGNORED {payload.action} {payload.ticker}")
        save_state(state)
        return {"status": "blocked", "reason": "auto_trade_off"}

    if not market["is_open"]:
        add_log("#f5b041", f"[STANDBY] US 23H MARKET CLOSED — IGNORED {payload.action} {payload.ticker}")
        save_state(state)
        return {"status": "standby", "reason": "market_closed"}

    action = payload.action.upper().strip()
    ticker = payload.ticker.upper().strip()
    company = payload.company or ticker

    if action == "BUY":
        caps = get_capital_summary(state)
        desired = compute_trade_size(state)
        allocated = min(desired, caps["available_capital"])
        if allocated < 10:
            add_log("#ff3b5c", f"[INSUFFICIENT FUNDS] {ticker} SKIPPED — AVAILABLE ${fmt_money(caps['available_capital'])}")
            save_state(state)
            return {"status": "skipped", "reason": "insufficient_recycled_capital"}

        tp1 = payload.tp1 or round(payload.price * 1.025, 2)
        tp2 = payload.tp2 or round(payload.price * 1.055, 2)
        tp3 = payload.tp3 or round(payload.price * 1.085, 2)
        sl = payload.sl or payload.trailing_stop or round(payload.price * 0.985, 2)

        state["positions"].insert(
            0,
            {
                "company": company,
                "ticker": ticker,
                "entry": round(payload.price, 2),
                "tp1": tp1,
                "tp2": tp2,
                "tp3": tp3,
                "sl": sl,
                "allocated": round(allocated, 2),
                "targets": [False, False, False],
                "openDollar": "+$0.00",
                "profitPct": "+0.00%",
                "isWin": True,
                "color": "#00d8ff",
            },
        )
        add_log(
            "#00d8ff",
            f"[|SMU|BOOM| WEBHOOK] BUY {ticker} ({company}) @ ${payload.price:.2f} | TP1 ${tp1:.2f} / TP2 ${tp2:.2f} / SL ${sl:.2f} | SIZE ${fmt_money(allocated)}",
        )
        save_state(state)
        return {"status": "opened", "ticker": ticker, "allocated": allocated}

    # Handle TP / SL / TRAILING_STOP / CLOSE
    res = close_position_by_ticker(ticker, payload.price, action)
    save_state(state)
    return {"status": "processed", **res}


@app.post("/api/simulate")
def simulate_signal():
    market = get_market_status(state)
    if not state["is_running"]:
        add_log("#ff3b5c", "[BLOCKED] AUTO-TRADE IS OFF — NO NEW TRADES OR PROFIT UPDATES PERMITTED")
        save_state(state)
        return get_state()

    if not market["is_open"]:
        add_log("#f5b041", "[STANDBY] US 23H MARKET CLOSED — NO TRADES OR PROFIT INCREASES DURING CLOSURE")
        save_state(state)
        return get_state()

    pool = [
        ("NVDA", "NVIDIA Corp.", 136.40),
        ("TSLA", "Tesla Inc.", 254.20),
        ("AAPL", "Apple Inc.", 232.80),
        ("SMCI", "Super Micro Comp.", 46.50),
        ("PLTR", "Palantir Tech.", 65.10),
        ("META", "Meta Platforms", 591.00),
        ("COIN", "Coinbase Global", 288.40),
        ("MSFT", "Microsoft Corp.", 428.90),
    ]

    if state["positions"]:
        pos = random.choice(state["positions"])
        pct_move = random.uniform(1.5, 5.2)
        exit_price = round(float(pos["entry"]) * (1 + pct_move / 100.0), 2)
        close_position_by_ticker(pos["ticker"], exit_price, "TRAILING TP", is_win_override=True)

    caps = get_capital_summary(state)
    desired = compute_trade_size(state)
    allocated = min(desired, caps["available_capital"])
    if allocated >= 10:
        ticker, company, base_p = random.choice(pool)
        entry = round(base_p * random.uniform(0.99, 1.01), 2)
        tp1 = round(entry * 1.025, 2)
        tp2 = round(entry * 1.055, 2)
        tp3 = round(entry * 1.085, 2)
        sl = round(entry * 0.985, 2)
        state["positions"].insert(
            0,
            {
                "company": company,
                "ticker": ticker,
                "entry": entry,
                "tp1": tp1,
                "tp2": tp2,
                "tp3": tp3,
                "sl": sl,
                "allocated": round(allocated, 2),
                "targets": [False, False, False],
                "openDollar": "+$0.00",
                "profitPct": "+0.00%",
                "isWin": True,
                "color": "#00d8ff",
            },
        )
        add_log(
            "#00d8ff",
            f"[MANUAL SMU|BOOM] BUY {ticker} @ ${entry:.2f} | TP1 ${tp1:.2f} / TP2 ${tp2:.2f} / SL ${sl:.2f} | SIZE ${fmt_money(allocated)}",
        )

    save_state(state)
    return get_state()


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
