import hashlib
import hmac
import json
import os
import random
import secrets
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATE_FILE = BASE_DIR / "state.json"
NY_TZ = ZoneInfo("America/New_York")

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin").strip() or "admin"
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "").strip()
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip() or hashlib.sha256(
    (DASHBOARD_PASSWORD or "sumou_tuwaiq_local_key").encode("utf-8")
).hexdigest()
SESSION_COOKIE_NAME = "sumou_auth"


def default_state() -> dict:
    return {
        "is_running": True,
        "market_test_override": False,
        "starting_capital": 50000.0,
        "total_net_profit": 0.0,
        "total_orders": 0,
        "win_count": 0,
        "max_positions": 10,
        "size_pct": 10.0,
        "fixed_amount": None,
        "shares_per_trade": None,
        "username": "",
        "uptime_seconds": 0,
        "verdicts": [],
        "positions": [],
        "ibkr_queue": [],
        "ibkr_bridge": {"connected": False, "last_seen": None, "account": "", "mode": "PAPER"},
        "logs": [
            {"ts": "INIT", "color": "#00ff88", "text": "[BACKEND] SUMOU TUWAIQ AUTO-TRADE READY · CLEAN SLATE ($0.00 P&L)"},
            {"ts": "INIT", "color": "#f5b041", "text": "[WEBHOOK] LISTENING AT /webhook/smuboom · MULTI-TIMEFRAME ISOLATION ACTIVE"},
        ],
    }


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                base = default_state()
                base.update(data)
                return base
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

app = FastAPI(title="SUMOU TUWAIQ AUTO TRADE // SMU|BOOM ENGINE")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def fmt_money(val: float) -> str:
    return f"{val:,.2f}"


def add_log(color: str, text: str) -> None:
    ts = datetime.now(NY_TZ).strftime("%H:%M:%S")
    state["logs"].append({"ts": ts, "color": color, "text": text})
    state["logs"] = state["logs"][-80:]


def make_session_token(username: str) -> str:
    sig = hmac.new(SESSION_SECRET.encode("utf-8"), username.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{username}:{sig}"


def verify_session_token(token: Optional[str]) -> bool:
    if not DASHBOARD_PASSWORD:
        return True
    if not token or ":" not in token:
        return False
    user, sig = token.split(":", 1)
    expected = hmac.new(SESSION_SECRET.encode("utf-8"), user.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected) and hmac.compare_digest(user, DASHBOARD_USER)


def require_auth(request: Request) -> None:
    if not DASHBOARD_PASSWORD:
        return
    token = request.cookies.get(SESSION_COOKIE_NAME) or request.headers.get("X-Auth-Token")
    if not verify_session_token(token):
        raise HTTPException(status_code=401, detail="Authentication required")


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


def compute_trade_allocation(st: dict, price: float) -> tuple[float, float]:
    """Returns (allocated_dollars, shares_count). Priority: shares_per_trade > fixed_amount > size_pct > 10%."""
    cap_info = get_capital_summary(st)
    current_cap = cap_info["current_capital"]
    shares_cfg = st.get("shares_per_trade")
    fixed_amt = st.get("fixed_amount")
    size_pct = st.get("size_pct")

    if shares_cfg is not None and float(shares_cfg) > 0 and price > 0:
        shares = float(shares_cfg)
        return round(shares * price, 2), round(shares, 4)
    if fixed_amt is not None and float(fixed_amt) > 0:
        dollars = float(fixed_amt)
        shares = round(dollars / price, 4) if price > 0 else 0.0
        return round(dollars, 2), shares
    if size_pct is not None and float(size_pct) > 0:
        dollars = (current_cap * float(size_pct)) / 100.0
        shares = round(dollars / price, 4) if price > 0 else 0.0
        return round(dollars, 2), shares
    dollars = current_cap * 0.10
    shares = round(dollars / price, 4) if price > 0 else 0.0
    return round(dollars, 2), shares


class LoginPayload(BaseModel):
    username: str = ""
    password: str = ""


class TogglePayload(BaseModel):
    is_running: Optional[bool] = None
    market_test_override: Optional[bool] = None


class ConfigPayload(BaseModel):
    starting_capital: Optional[float] = None
    max_positions: Optional[int] = None
    size_pct: Optional[float] = None
    fixed_amount: Optional[float] = None
    shares_per_trade: Optional[float] = None


class CredentialsPayload(BaseModel):
    username: str = ""
    password: str = ""


class WebhookPayload(BaseModel):
    action: str = "BUY"  # BUY, TP1..TP8, SL, TRAILING_STOP, CLOSE
    ticker: str
    timeframe: Optional[str] = None
    company: Optional[str] = None
    price: float
    tp1: Optional[float] = None
    tp2: Optional[float] = None
    tp3: Optional[float] = None
    sl: Optional[float] = None
    trailing_stop: Optional[float] = None
    qty: Optional[str] = None
    target_num: Optional[int] = None
    net_pnl_pct: Optional[float] = None
    secret: Optional[str] = None


def normalize_tf_label(raw_tf: Optional[str]) -> str:
    tf = (raw_tf or "").strip()
    if not tf:
        return ""
    mapping = {"15": "15m", "60": "1h", "240": "4h", "D": "1D", "W": "1W", "M": "1M"}
    if tf in mapping:
        return mapping[tf]
    if tf.isdigit():
        mins = int(tf)
        if mins >= 60 and mins % 60 == 0:
            return f"{mins // 60}h"
        return f"{mins}m"
    return tf


def format_pos_key(symbol: str, tf_label: str) -> str:
    return f"{symbol} [{tf_label}]" if tf_label else symbol


@app.get("/", response_class=HTMLResponse)
def serve_home():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="index.html not found")
    return FileResponse(index_path)


@app.get("/api/auth/status")
def auth_status(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME) or request.headers.get("X-Auth-Token")
    return {
        "auth_required": bool(DASHBOARD_PASSWORD),
        "authenticated": verify_session_token(token),
        "webhook_secret_enabled": bool(WEBHOOK_SECRET),
    }


@app.post("/api/auth/login")
def auth_login(payload: LoginPayload, response: Response):
    if not DASHBOARD_PASSWORD:
        return {"authenticated": True, "auth_required": False}
    user_ok = secrets.compare_digest(payload.username.strip(), DASHBOARD_USER)
    pass_ok = secrets.compare_digest(payload.password, DASHBOARD_PASSWORD)
    if not (user_ok and pass_ok):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = make_session_token(DASHBOARD_USER)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=7 * 86400,
    )
    return {"authenticated": True, "auth_required": True, "username": DASHBOARD_USER}


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE_NAME)
    return {"authenticated": False}


@app.get("/api/state")
def get_state(request: Request):
    require_auth(request)
    market = get_market_status(state)
    caps = get_capital_summary(state)
    return {
        **state,
        "market": market,
        "auth_required": bool(DASHBOARD_PASSWORD),
        "webhook_secret_enabled": bool(WEBHOOK_SECRET),
        **caps,
    }


@app.post("/api/toggle")
def toggle_engine(payload: TogglePayload, request: Request):
    require_auth(request)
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
    return get_state(request)


@app.post("/api/config")
def update_config(payload: ConfigPayload, request: Request):
    require_auth(request)
    if payload.starting_capital is not None and payload.starting_capital >= 100:
        state["starting_capital"] = float(payload.starting_capital)
    if "max_positions" in payload.model_fields_set:
        mp = int(payload.max_positions) if payload.max_positions is not None else 0
        state["max_positions"] = max(0, mp)
    if "size_pct" in payload.model_fields_set:
        state["size_pct"] = float(payload.size_pct) if (payload.size_pct and payload.size_pct > 0) else None
    if "fixed_amount" in payload.model_fields_set:
        state["fixed_amount"] = float(payload.fixed_amount) if (payload.fixed_amount and payload.fixed_amount > 0) else None
    if "shares_per_trade" in payload.model_fields_set:
        state["shares_per_trade"] = float(payload.shares_per_trade) if (payload.shares_per_trade and payload.shares_per_trade > 0) else None

    caps = get_capital_summary(state)
    add_log(
        "#f5b041",
        f"[CONFIG UPDATED] CAP ${fmt_money(state['starting_capital'])} | MAX TRADES: {state['max_positions'] or 'UNLIMITED'} | "
        f"SIZE: {state['shares_per_trade'] or state['fixed_amount'] or state['size_pct'] or 10} "
        f"{'SHARES' if state['shares_per_trade'] else '$' if state['fixed_amount'] else '%'} | EQUITY ${fmt_money(caps['current_capital'])}",
    )
    save_state(state)
    return get_state(request)


@app.post("/api/reset")
def reset_stats(request: Request):
    require_auth(request)
    keep_running = state.get("is_running", True)
    keep_override = state.get("market_test_override", False)
    keep_cap = state.get("starting_capital", 50000.0)
    keep_max = state.get("max_positions", 10)
    keep_pct = state.get("size_pct", 10.0)
    keep_fixed = state.get("fixed_amount", None)
    keep_shares = state.get("shares_per_trade", None)

    fresh = default_state()
    fresh["is_running"] = keep_running
    fresh["market_test_override"] = keep_override
    fresh["starting_capital"] = keep_cap
    fresh["max_positions"] = keep_max
    fresh["size_pct"] = keep_pct
    fresh["fixed_amount"] = keep_fixed
    fresh["shares_per_trade"] = keep_shares
    state.clear()
    state.update(fresh)
    add_log("#00d8ff", "[RESET] ALL PREVIOUS PROFITS & TRADES CLEARED — CLEAN SLATE READY")
    save_state(state)
    return get_state(request)


@app.post("/api/credentials")
def save_credentials(payload: CredentialsPayload, request: Request):
    require_auth(request)
    user = payload.username.strip()
    if not user or not payload.password:
        raise HTTPException(status_code=400, detail="Username and password required")
    state["username"] = user
    add_log("#00ff88", f"[AUTH] IBKR ACCOUNT CREDENTIALS LINKED FOR USER '{user}'")
    save_state(state)
    return {"status": "ok", "username": user}


def close_position_by_ticker(
    ticker: str,
    exit_price: float,
    reason: str,
    is_win_override: Optional[bool] = None,
    symbol_fallback: Optional[str] = None,
) -> dict:
    idx = next((i for i, p in enumerate(state["positions"]) if p["ticker"].upper() == ticker.upper()), None)
    if idx is None and symbol_fallback and ticker == symbol_fallback:
        idx = next(
            (i for i, p in enumerate(state["positions"]) if p.get("symbol", p["ticker"]).upper() == symbol_fallback.upper()),
            None,
        )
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
    if WEBHOOK_SECRET and not secrets.compare_digest(payload.secret or "", WEBHOOK_SECRET):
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
    symbol = payload.ticker.upper().strip()
    tf_label = normalize_tf_label(payload.timeframe)
    pos_key = format_pos_key(symbol, tf_label)
    company = payload.company or symbol

    if action == "BUY":
        max_pos = int(state.get("max_positions") or 0)
        if max_pos > 0 and len(state["positions"]) >= max_pos:
            add_log("#ff3b5c", f"[MAX TRADES REACHED] {pos_key} SKIPPED ({len(state['positions'])}/{max_pos} OPEN)")
            save_state(state)
            return {"status": "skipped", "reason": "max_positions_reached", "max_positions": max_pos}

        caps = get_capital_summary(state)
        desired, shares = compute_trade_allocation(state, payload.price)
        allocated = min(desired, caps["available_capital"])
        if allocated < 10:
            add_log("#ff3b5c", f"[INSUFFICIENT FUNDS] {pos_key} SKIPPED — AVAILABLE ${fmt_money(caps['available_capital'])}")
            save_state(state)
            return {"status": "skipped", "reason": "insufficient_recycled_capital"}

        if payload.price > 0 and allocated < desired:
            shares = round(allocated / payload.price, 4)

        tp1 = payload.tp1 or round(payload.price * 1.025, 2)
        tp2 = payload.tp2 or round(payload.price * 1.055, 2)
        tp3 = payload.tp3 or round(payload.price * 1.085, 2)
        sl = payload.sl or payload.trailing_stop or round(payload.price * 0.985, 2)

        state["positions"].insert(
            0,
            {
                "company": company,
                "ticker": pos_key,
                "symbol": symbol,
                "timeframe": tf_label,
                "entry": round(payload.price, 2),
                "tp1": tp1,
                "tp2": tp2,
                "tp3": tp3,
                "sl": sl,
                "shares": shares,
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
            f"[|SMU|BOOM| WEBHOOK] BUY {pos_key} ({company}) @ ${payload.price:.2f} | {shares} SH | SIZE ${fmt_money(allocated)}",
        )
        cmd = {
            "id": str(uuid.uuid4())[:12],
            "ts": datetime.now(NY_TZ).strftime("%H:%M:%S"),
            "action": "BUY",
            "ticker": pos_key,
            "symbol": symbol,
            "timeframe": tf_label,
            "shares": shares,
            "price": round(payload.price, 2),
            "sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "outside_rth": True,
        }
        state.setdefault("ibkr_queue", []).append(cmd)
        state["ibkr_queue"] = state["ibkr_queue"][-100:]
        save_state(state)
        return {
            "status": "opened",
            "ticker": pos_key,
            "symbol": symbol,
            "timeframe": tf_label,
            "shares": shares,
            "allocated": allocated,
        }

    res = close_position_by_ticker(pos_key, payload.price, action, symbol_fallback=symbol)
    cmd = {
        "id": str(uuid.uuid4())[:12],
        "ts": datetime.now(NY_TZ).strftime("%H:%M:%S"),
        "action": action,
        "ticker": pos_key,
        "symbol": symbol,
        "timeframe": tf_label,
        "qty": payload.qty or "",
        "target_num": payload.target_num,
        "price": round(payload.price, 2),
        "outside_rth": True,
    }
    state.setdefault("ibkr_queue", []).append(cmd)
    state["ibkr_queue"] = state["ibkr_queue"][-100:]
    save_state(state)
    return {"status": "processed", "ticker": pos_key, **res}


@app.post("/api/simulate")
def simulate_signal(request: Request):
    require_auth(request)
    market = get_market_status(state)
    if not state["is_running"]:
        add_log("#ff3b5c", "[BLOCKED] AUTO-TRADE IS OFF — NO NEW TRADES OR PROFIT UPDATES PERMITTED")
        save_state(state)
        return get_state(request)

    if not market["is_open"]:
        add_log("#f5b041", "[STANDBY] US 23H MARKET CLOSED — NO TRADES OR PROFIT UPDATES DURING CLOSURE")
        save_state(state)
        return get_state(request)

    universe = [
        ("Super Micro Comp.", "SMCI", 46.80, "#f5b041"),
        ("Advanced Micro Dev.", "AMD", 143.50, "#00ff88"),
        ("Arm Holdings", "ARM", 138.20, "#00d8ff"),
        ("Broadcom Inc.", "AVGO", 182.40, "#00ff88"),
        ("IonQ Inc.", "IONQ", 34.25, "#f5b041"),
        ("CrowdStrike", "CRWD", 352.10, "#00d8ff"),
    ]
    tf_choice = random.choice(["15m", "1h", "4h"])
    company, symbol, entry, clr = random.choice(universe)
    pos_key = format_pos_key(symbol, tf_choice)
    max_pos = int(state.get("max_positions") or 0)
    caps = get_capital_summary(state)
    desired, shares = compute_trade_allocation(state, entry)

    can_open = (max_pos == 0 or len(state["positions"]) < max_pos) and caps["available_capital"] >= min(desired, 100)
    if (len(state["positions"]) == 0 or random.random() > 0.45) and can_open:
        allocated = min(desired, caps["available_capital"])
        if entry > 0 and allocated < desired:
            shares = round(allocated / entry, 4)
        tp1 = round(entry * 1.03, 2)
        tp2 = round(entry * 1.06, 2)
        tp3 = round(entry * 1.09, 2)
        sl = round(entry * 0.985, 2)
        state["positions"].insert(
            0,
            {
                "company": company,
                "ticker": pos_key,
                "symbol": symbol,
                "timeframe": tf_choice,
                "entry": entry,
                "tp1": tp1,
                "tp2": tp2,
                "tp3": tp3,
                "sl": sl,
                "shares": shares,
                "allocated": round(allocated, 2),
                "targets": [False, False, False],
                "openDollar": "+$0.00",
                "profitPct": "+0.00%",
                "isWin": True,
                "color": clr,
            },
        )
        add_log("#00d8ff", f"[SIMULATION] BUY {pos_key} @ ${entry:.2f} | {shares} SH | SIZE ${fmt_money(allocated)}")
    elif state["positions"]:
        target_pos = random.choice(state["positions"])
        is_win = random.random() > 0.22
        mult = random.uniform(1.02, 1.07) if is_win else random.uniform(0.975, 0.992)
        exit_p = round(float(target_pos["entry"]) * mult, 2)
        close_position_by_ticker(target_pos["ticker"], exit_p, "TP1" if is_win else "SL", is_win_override=is_win)
    else:
        add_log("#ff3b5c", f"[SIMULATION SKIPPED] MAX TRADES ({max_pos}) OR INSUFFICIENT CAPITAL")

    save_state(state)
    return get_state(request)



class IbkrAckPayload(BaseModel):
    command_id: str
    status: str = "submitted"
    order_id: Optional[int] = None
    filled_qty: Optional[float] = None
    avg_price: Optional[float] = None
    message: str = ""
    account: str = ""
    mode: str = "PAPER"


def verify_bridge_auth(request: Request, secret: Optional[str] = None) -> None:
    if WEBHOOK_SECRET:
        provided = secret or request.headers.get("X-Webhook-Secret", "")
        if provided and secrets.compare_digest(provided, WEBHOOK_SECRET):
            return
        require_auth(request)


@app.get("/api/ibkr/pending")
def get_ibkr_pending(request: Request, secret: Optional[str] = None, account: str = "", mode: str = "PAPER"):
    verify_bridge_auth(request, secret)
    now_str = datetime.now(NY_TZ).strftime("%Y-%m-%d %H:%M:%S ET")
    bridge = state.setdefault("ibkr_bridge", {})
    bridge["connected"] = True
    bridge["last_seen"] = now_str
    if account:
        bridge["account"] = account
    if mode:
        bridge["mode"] = mode
    return {"commands": list(state.get("ibkr_queue", [])), "bridge": bridge}


@app.post("/api/ibkr/ack")
def ack_ibkr_command(payload: IbkrAckPayload, request: Request, secret: Optional[str] = None):
    verify_bridge_auth(request, secret)
    queue = state.setdefault("ibkr_queue", [])
    cmd = next((c for c in queue if c.get("id") == payload.command_id), None)
    state["ibkr_queue"] = [c for c in queue if c.get("id") != payload.command_id]
    if payload.account:
        state.setdefault("ibkr_bridge", {})["account"] = payload.account
    if payload.mode:
        state.setdefault("ibkr_bridge", {})["mode"] = payload.mode

    sym = cmd.get("ticker", "ORDER") if cmd else payload.command_id
    act = cmd.get("action", "IBKR") if cmd else "IBKR"
    if payload.status == "error":
        add_log("#ff3b5c", f"[IBKR ERROR] {act} {sym}: {payload.message}")
    else:
        oid = f"#{payload.order_id}" if payload.order_id else ""
        qty_txt = f"{payload.filled_qty} SH" if payload.filled_qty else ""
        px_txt = f"@ ${payload.avg_price:.2f}" if payload.avg_price else ""
        add_log("#00ff88", f"[IBKR {payload.mode}] {act} {sym} {qty_txt} {px_txt} {oid} ({payload.status.upper()})".strip())
    save_state(state)
    return {"ok": True, "remaining": len(state["ibkr_queue"])}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
