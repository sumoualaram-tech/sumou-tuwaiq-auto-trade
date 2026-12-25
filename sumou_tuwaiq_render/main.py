import hashlib
import hmac
import json
import time
import os
import random
import re
import secrets
import threading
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

_save_lock = threading.Lock()
_save_timer: Optional[threading.Timer] = None


def _today_ny() -> str:
    return datetime.now(NY_TZ).strftime("%Y-%m-%d")


VALID_BUY_TIFS = ("30M", "1H", "DAY", "GTC", "GTD")


def is_buy_tif_valid(st: dict) -> bool:
    tif = str(st.get("buy_tif") or "").strip().upper()
    if tif not in VALID_BUY_TIFS:
        return False
    if tif == "GTD":
        gtd = str(st.get("buy_gtd_date") or "").strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", gtd):
            return False
    return True


def default_state() -> dict:
    return {
        "is_running": False,
        "buy_tif": None,
        "buy_gtd_date": "",
        "market_test_override": False,
        "duplicate_guard": True,
        "daily_loss_limit": None,
        "daily_pnl_date": _today_ny(),
        "daily_realized_pnl": 0.0,
        "starting_capital": 50000.0,
        "total_net_profit": 0.0,
    "total_commissions": 0.0,
        "total_orders": 0,
        "win_count": 0,
        "max_positions": 10,
        "size_pct": 10.0,
        "fixed_amount": None,
        "shares_per_trade": None,
        "username": "",
        "uptime_seconds": 0,
        "tf_stats": {
            "15m": {"orders": 0, "wins": 0, "pnl": 0.0},
            "1h": {"orders": 0, "wins": 0, "pnl": 0.0},
            "4h": {"orders": 0, "wins": 0, "pnl": 0.0},
        },
        "verdicts": [],
        "cancelled_orders": [],
        "positions": [],
        "ibkr_queue": [],
        "ibkr_bridge": {"connected": False, "last_seen": None, "account": "", "mode": "PAPER"},
        "logs": [
            {"ts": "INIT", "color": "#00ff88", "text": "[BACKEND] SUMOU TUWAIQ AUTO-TRADE v5.0 READY · UNLIMITED TARGETS + PARTIAL EXITS"},
            {"ts": "INIT", "color": "#f5b041", "text": "[WEBHOOK] LISTENING AT /webhook/smuboom · MULTI-TIMEFRAME ISOLATION ACTIVE"},
        ],
    }


def _write_state_disk(snapshot: str) -> None:
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(snapshot)
        tmp.replace(STATE_FILE)
    except Exception:
        pass


def save_state(st: dict, immediate: bool = False) -> None:
    global _save_timer
    try:
        snapshot = json.dumps(st, ensure_ascii=False, indent=2)
    except Exception:
        return
    if immediate:
        with _save_lock:
            if _save_timer is not None:
                _save_timer.cancel()
                _save_timer = None
            _write_state_disk(snapshot)
        return
    with _save_lock:
        if _save_timer is not None:
            _save_timer.cancel()
        _save_timer = threading.Timer(0.35, _write_state_disk, args=(snapshot,))
        _save_timer.daemon = True
        _save_timer.start()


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
    save_state(st, immediate=True)
    return st


state = load_state()

app = FastAPI(title="SUMOU TUWAIQ AUTO TRADE // SMU|BOOM ENGINE v5.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def fmt_money(val: float) -> str:
    return f"{val:,.2f}"


def fmt_px(val: float) -> str:
    return f"{val:.4f}" if abs(val) < 5 else f"{val:.2f}"


def fmt_duration(opened_iso: Optional[str]) -> str:
    if not opened_iso:
        return "<1D"
    try:
        dt = datetime.fromisoformat(opened_iso)
        secs = max(0, int((datetime.now(NY_TZ) - dt).total_seconds()))
        days = secs // 86400
        if days >= 1:
            return f"{days}D"
        hrs = secs // 3600
        if hrs >= 1:
            return f"{hrs}H"
        mins = max(1, secs // 60)
        return f"{mins}M"
    except Exception:
        return "<1D" 


def add_log(color: str, text: str) -> None:
    ts = datetime.now(NY_TZ).strftime("%H:%M:%S")
    state["logs"].append({"ts": ts, "color": color, "text": text})
    state["logs"] = state["logs"][-100:]


def roll_daily_pnl_if_needed(st: dict) -> None:
    today = _today_ny()
    if st.get("daily_pnl_date") != today:
        st["daily_pnl_date"] = today
        st["daily_realized_pnl"] = 0.0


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
    weekday_idx = now_ny.weekday()
    is_weekend = weekday_idx >= 5
    is_daily_break = now_ny.hour == 17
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
        "et_clock": now_ny.strftime("%Y-%m-%d · %H:%M:%S ET (%a)").upper(),
    }


def get_capital_summary(st: dict) -> dict:
    start_cap = float(st.get("starting_capital", 100000.0) or 100000.0)
    realized_total = float(st.get("total_net_profit", 0.0) or 0.0)
    unrealized_total = 0.0
    allocated = 0.0
    for p in st.get("positions", []):
        refresh_position_metrics(p)
        unrealized_total += float(p.get("unrealized_pnl", 0.0) or 0.0)
        allocated += float(p.get("allocated", 0.0) or 0.0)
    realized_cap = start_cap + realized_total
    live_net_pnl = realized_total + unrealized_total
    live_equity = start_cap + live_net_pnl
    live_roi_pct = (unrealized_total / allocated) * 100.0 if allocated > 0 else 0.0
    available = max(0.0, realized_cap - allocated)
    total_comm = float(st.get("total_commissions", 0.0) or 0.0)
    return {
        "current_capital": round(live_equity, 2),
        "realized_capital": round(realized_cap, 2),
        "live_equity": round(live_equity, 2),
        "total_realized_pnl": round(realized_total, 2),
        "total_unrealized_pnl": round(unrealized_total, 2),
        "live_net_pnl": round(live_net_pnl, 2),
        "live_roi_pct": round(live_roi_pct, 2),
        "total_commissions": round(total_comm, 2),
        "net_after_commissions": round(live_net_pnl - total_comm, 2),
        "allocated_capital": round(allocated, 2),
        "available_capital": round(available, 2),
    }


def _parse_money_str(val: str) -> float:
    try:
        s = str(val or "").replace("$", "").replace(",", "").replace("+", "").strip()
        return float(s) if s else 0.0
    except Exception:
        return 0.0


def estimate_ibkr_commission(shares: float, price: float) -> float:
    """IBKR Tiered US stock estimate: $0.0035/sh, min $0.35, max 0.5% of trade value."""
    if shares <= 0 or price <= 0:
        return 0.0
    trade_val = shares * price
    return round(min(trade_val * 0.005, max(0.35, shares * 0.0035)), 2)


def compute_execution_stats(st: dict) -> dict:
    verdicts = list(st.get("verdicts", []))
    start_cap = float(st.get("starting_capital", 100000.0) or 100000.0)
    gross_profit = 0.0
    gross_loss = 0.0
    wins = 0
    losses = 0

    # Walk oldest -> newest for drawdown curve
    eq = start_cap
    peak = start_cap
    max_dd_pct = 0.0
    for v in reversed(verdicts):
        pnl = float(v["chunkPnl"]) if v.get("chunkPnl") is not None else _parse_money_str(v.get("pnlDollar", "0"))
        if pnl > 0:
            wins += 1
            gross_profit += pnl
        elif pnl < 0:
            losses += 1
            gross_loss += abs(pnl)
        eq += pnl
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = ((eq - peak) / peak) * 100.0
            if dd < max_dd_pct:
                max_dd_pct = dd

    total_exits = wins + losses
    win_rate = round((wins / total_exits) * 100.0, 1) if total_exits > 0 else 0.0
    loss_rate = round((losses / total_exits) * 100.0, 1) if total_exits > 0 else 0.0
    be_rate = round(max(0.0, 100.0 - win_rate - loss_rate), 1) if total_exits > 0 else 0.0
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (9.99 if gross_profit > 0 else 0.0)
    est_comm = round(float(st.get("total_commissions", 0.0) or 0.0), 2)
    net_after_comm = round(float(st.get("total_net_profit", 0.0) or 0.0) - est_comm, 2)
    return {
        "total_exits": total_exits,
        "winning_exits": wins,
        "losing_exits": losses,
        "win_rate": win_rate,
        "loss_rate": loss_rate,
        "be_rate": be_rate,
        "profit_factor": pf,
        "max_drawdown": round(max_dd_pct, 2),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "total_commissions": est_comm,
        "net_after_commissions": net_after_comm,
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


def parse_qty_to_sell(qty_str: Optional[str], remaining_shares: float, total_shares: float, qty_mode: Optional[str] = None) -> float:
    """STRICT PASS-THROUGH: NEVER invent 100% or any default % when qty is missing or invalid."""
    if remaining_shares <= 0:
        return 0.0
    raw = (qty_str or "").strip()
    if not raw:
        return 0.0
    if raw.endswith("%"):
        try:
            pct = float(raw[:-1].strip())
            if pct <= 0:
                return 0.0
            if pct >= 99.9:
                return remaining_shares
            use_remaining = (qty_mode or "").strip().lower() == "remaining"
            base = remaining_shares if use_remaining else (total_shares if total_shares > 0 else remaining_shares)
            calc = round(base * (pct / 100.0), 4)
            return min(remaining_shares, max(0.0, calc))
        except ValueError:
            return 0.0
    try:
        sh = float(raw)
        if sh <= 0:
            return 0.0
        return min(remaining_shares, round(sh, 4))
    except ValueError:
        return 0.0


def refresh_position_metrics(pos: dict) -> None:
    entry = float(pos.get("entry", 0.0) or 0.0)
    last_px = float(pos.get("last_price", entry) or entry)
    tot_sh = float(pos.get("total_shares", pos.get("shares", 0.0)) or 0.0)
    sold_sh = float(pos.get("sold_shares", 0.0) or 0.0)
    rem = max(0.0, float(pos.get("remaining_shares", pos.get("shares", 0.0)) or 0.0))
    pos["total_shares"] = round(tot_sh, 4)
    pos["sold_shares"] = round(sold_sh, 4)
    pos["remaining_shares"] = round(rem, 4)
    pos["shares"] = round(rem, 4)
    realized = float(pos.get("realized_pnl", 0.0) or 0.0)
    unrealized = (last_px - entry) * rem if entry > 0 else 0.0
    total_pnl = realized + unrealized
    orig_alloc = float(pos.get("initial_allocated", pos.get("allocated", 0.0)) or (entry * tot_sh))
    pos["initial_allocated"] = round(orig_alloc, 2)
    buy_comm = float(pos.get("buy_commission", 0.0) or 0.0)
    comms = float(pos.get("commissions", buy_comm) or 0.0)
    pos["commissions"] = round(comms, 2)
    pos["total_cost_with_comm"] = round(orig_alloc + comms, 2)
    exit_sh = float(pos.get("exit_shares_sum", 0.0) or 0.0)
    exit_val = float(pos.get("exit_value_sum", 0.0) or 0.0)
    pos["avg_exit_px"] = round(exit_val / exit_sh, 4) if exit_sh > 0 else 0.0
    pct = (total_pnl / orig_alloc) * 100.0 if orig_alloc > 0 else (((last_px - entry) / entry) * 100.0 if entry > 0 else 0.0)
    is_win = total_pnl >= 0
    sign = "+" if total_pnl >= 0 else "-"
    chng_val = (last_px - entry) if entry > 0 else 0.0
    chng_pct = ((last_px - entry) / entry) * 100.0 if entry > 0 else 0.0
    pos["chng"] = round(chng_val, 4)
    pos["chngPct"] = round(chng_pct, 2)
    pos["unrealized_pnl"] = round(unrealized, 2)
    pos["total_trade_pnl"] = round(total_pnl, 2)
    pos["total_trade_pct"] = round(pct, 2)
    pos["openDollar"] = f"{sign}${fmt_money(abs(total_pnl))}"
    pos["profitPct"] = f"{sign}{abs(pct):.2f}%"
    pos["isWin"] = is_win
    pos["color"] = "#00ff88" if is_win else "#ff3b5c"
    if "initial_sl" not in pos and pos.get("sl"):
        pos["initial_sl"] = float(pos.get("sl"))
    if "trailing_stop" not in pos and pos.get("sl"):
        pos["trailing_stop"] = float(pos.get("sl"))


def record_tf_stat(tf_label: str, delta: float, is_win: bool) -> None:
    tf_key = tf_label if tf_label in ("15m", "1h", "4h") else None
    if not tf_key:
        return
    tf_stats = state.setdefault("tf_stats", {
        "15m": {"orders": 0, "wins": 0, "pnl": 0.0},
        "1h": {"orders": 0, "wins": 0, "pnl": 0.0},
        "4h": {"orders": 0, "wins": 0, "pnl": 0.0},
    })
    bucket = tf_stats.setdefault(tf_key, {"orders": 0, "wins": 0, "pnl": 0.0})
    bucket["orders"] = int(bucket.get("orders", 0)) + 1
    if is_win:
        bucket["wins"] = int(bucket.get("wins", 0)) + 1
    bucket["pnl"] = round(float(bucket.get("pnl", 0.0)) + delta, 2)


class LoginPayload(BaseModel):
    username: str = ""
    password: str = ""


class TogglePayload(BaseModel):
    is_running: Optional[bool] = None
    market_test_override: Optional[bool] = None
    duplicate_guard: Optional[bool] = None


class ConfigPayload(BaseModel):
    starting_capital: Optional[float] = None
    buy_tif: Optional[str] = None
    buy_gtd_date: Optional[str] = None
    max_positions: Optional[int] = None
    size_pct: Optional[float] = None
    fixed_amount: Optional[float] = None
    shares_per_trade: Optional[float] = None
    daily_loss_limit: Optional[float] = None
    duplicate_guard: Optional[bool] = None


class CredentialsPayload(BaseModel):
    username: str = ""
    password: str = ""


class ClosePositionPayload(BaseModel):
    ticker: str
    price: Optional[float] = None


class WebhookPayload(BaseModel):
    action: str = "BUY"  # BUY, TP1..TPn, SL, TRAILING_STOP, CLOSE
    ticker: str
    indicator: Optional[str] = None
    strategy: Optional[str] = None
    source: Optional[str] = None
    timeframe: Optional[str] = None
    company: Optional[str] = None
    price: float
    tp1: Optional[float] = None
    tp2: Optional[float] = None
    tp3: Optional[float] = None
    sl: Optional[float] = None
    trailing_stop: Optional[float] = None
    qty: Optional[str] = None
    qty_mode: Optional[str] = None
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


def normalize_indicator_label(raw_ind: Optional[str]) -> str:
    txt = (raw_ind or "").strip()
    return txt.upper() if txt else "SMU|BOOM"


def format_pos_key(symbol: str, tf_label: str, indicator_label: str = "SMU|BOOM") -> str:
    ind = normalize_indicator_label(indicator_label)
    if tf_label:
        return f"{symbol} · {ind} [{tf_label}]"
    return f"{symbol} · {ind}"


def record_cancelled_order(ticker: str, symbol: str, indicator: str, tf_label: str, action: str, qty: str, reason: str, status_tag: str = "CANCELLED", filled_qty: float = 0.0, price: float = 0.0) -> None:
    entry = {
        "id": str(uuid.uuid4())[:10],
        "ts": datetime.now(NY_TZ).strftime("%Y-%m-%d %H:%M:%S ET"),
        "ticker": ticker,
        "symbol": symbol,
        "indicator": indicator,
        "timeframe": tf_label,
        "action": action,
        "qty": qty or "—",
        "filled_qty": round(float(filled_qty or 0.0), 4),
        "price": round(float(price or 0.0), 4),
        "status": status_tag,
        "reason": reason,
    }
    arr = state.setdefault("cancelled_orders", [])
    arr.insert(0, entry)
    state["cancelled_orders"] = arr[:200]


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
    roll_daily_pnl_if_needed(state)
    market = get_market_status(state)
    caps = get_capital_summary(state)
    exec_stats = compute_execution_stats(state)
    return {
        **state,
        "market": market,
        "execution_stats": exec_stats,
        "auth_required": bool(DASHBOARD_PASSWORD),
        "webhook_secret_enabled": bool(WEBHOOK_SECRET),
        **caps,
    }


@app.post("/api/toggle")
def toggle_engine(payload: TogglePayload, request: Request):
    require_auth(request)
    if payload.is_running is not None:
        if payload.is_running and not is_buy_tif_valid(state):
            add_log("#ffe600", "[LOCKED] CANNOT ENABLE AUTO-TRADE — SELECT BUY TIF (30M / 1H / DAY / GTC / GTD) FIRST")
            save_state(state)
            raise HTTPException(
                status_code=400,
                detail="يجب اختيار صلاحية أمر الشراء (BUY TIF) قبل تفعيل الأوتوتريد",
            )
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
    if payload.duplicate_guard is not None:
        state["duplicate_guard"] = payload.duplicate_guard
        add_log(
            "#00d8ff",
            f"[GUARD] DUPLICATE GUARD {'ENABLED' if state['duplicate_guard'] else 'DISABLED'}",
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
    if "daily_loss_limit" in payload.model_fields_set:
        state["daily_loss_limit"] = float(payload.daily_loss_limit) if (payload.daily_loss_limit and payload.daily_loss_limit > 0) else None
    if "duplicate_guard" in payload.model_fields_set and payload.duplicate_guard is not None:
        state["duplicate_guard"] = bool(payload.duplicate_guard)
    if "buy_tif" in payload.model_fields_set:
        raw_tif = str(payload.buy_tif or "").strip().upper()
        state["buy_tif"] = raw_tif if raw_tif in VALID_BUY_TIFS else None
        if state["buy_tif"] != "GTD":
            state["buy_gtd_date"] = ""
    if "buy_gtd_date" in payload.model_fields_set:
        state["buy_gtd_date"] = str(payload.buy_gtd_date or "").strip()
    if state.get("is_running") and not is_buy_tif_valid(state):
        state["is_running"] = False
        add_log("#ffe600", "[LOCKED] AUTO-TRADE PAUSED — BUY TIF CLEARED OR GTD DATE MISSING")

    caps = get_capital_summary(state)
    dll_txt = f" | DAILY LOSS LIMIT: ${fmt_money(state['daily_loss_limit'])}" if state.get("daily_loss_limit") else ""
    add_log(
        "#f5b041",
        f"[CONFIG UPDATED] CAP ${fmt_money(state['starting_capital'])} | MAX TRADES: {state['max_positions'] or 'UNLIMITED'} | "
        f"SIZE: {state['shares_per_trade'] or state['fixed_amount'] or state['size_pct'] or 10} "
        f"{'SHARES' if state['shares_per_trade'] else '$' if state['fixed_amount'] else '%'}{dll_txt} | EQUITY ${fmt_money(caps['current_capital'])}",
    )
    save_state(state)
    return get_state(request)


@app.post("/api/reset")
def reset_stats(request: Request):
    require_auth(request)
    keep_running = state.get("is_running", True)
    keep_override = state.get("market_test_override", False)
    keep_dup = state.get("duplicate_guard", True)
    keep_dll = state.get("daily_loss_limit", None)
    keep_cap = state.get("starting_capital", 50000.0)
    keep_max = state.get("max_positions", 10)
    keep_pct = state.get("size_pct", 10.0)
    keep_fixed = state.get("fixed_amount", None)
    keep_shares = state.get("shares_per_trade", None)
    keep_tif = state.get("buy_tif", None)
    keep_gtd = state.get("buy_gtd_date", "")

    fresh = default_state()
    fresh["is_running"] = keep_running
    fresh["market_test_override"] = keep_override
    fresh["duplicate_guard"] = keep_dup
    fresh["daily_loss_limit"] = keep_dll
    fresh["starting_capital"] = keep_cap
    fresh["max_positions"] = keep_max
    fresh["size_pct"] = keep_pct
    fresh["fixed_amount"] = keep_fixed
    fresh["shares_per_trade"] = keep_shares
    fresh["buy_tif"] = keep_tif
    fresh["buy_gtd_date"] = keep_gtd
    state.clear()
    state.update(fresh)
    add_log("#00d8ff", "[RESET] ALL PREVIOUS PROFITS & TRADES CLEARED — CLEAN SLATE READY")
    save_state(state, immediate=True)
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


def process_exit_event(
    ticker: str,
    exit_price: float,
    reason: str,
    qty_str: Optional[str] = None,
    target_num: Optional[int] = None,
    is_win_override: Optional[bool] = None,
    symbol_fallback: Optional[str] = None,
    qty_mode: Optional[str] = None,
) -> dict:
    roll_daily_pnl_if_needed(state)
    idx = next((i for i, p in enumerate(state["positions"]) if p["ticker"].upper() == ticker.upper()), None)
    if idx is None:
        return {"closed": False, "partial": False, "message": f"No open position for {ticker}"}

    pos = state["positions"][idx]
    entry = float(pos.get("entry", 0.0))
    total_shares = float(pos.get("total_shares", pos.get("shares", 0.0)))
    rem_shares = float(pos.get("remaining_shares", pos.get("shares", 0.0)))
    sold_shares = float(pos.get("sold_shares", 0.0))
    pos["total_shares"] = total_shares
    pos["last_price"] = round(exit_price, 4)

    # Detect target number if TPn
    t_num = target_num
    m_tp = re.match(r"^TP(\d+)$", reason.upper())
    if m_tp and not t_num:
        t_num = int(m_tp.group(1))
    is_tp_event = bool(m_tp) or reason.upper().startswith("TP")
    is_full_exit = reason.upper() in ("SL", "TRAILING_STOP", "CLOSE", "MANUAL_CLOSE")

    if is_tp_event and t_num and t_num >= 1:
        targets = pos.setdefault("targets", [False, False, False])
        while len(targets) < t_num:
            targets.append(False)
        targets[t_num - 1] = True

    if reason.upper() in ("MANUAL_CLOSE", "SL", "TRAILING_STOP", "CLOSE"):
        sell_shares = rem_shares
    else:
        raw_q = (qty_str or "").strip()
        if not raw_q:
            return {"closed": False, "partial": False, "rejected": True, "message": f"Missing qty from indicator for {ticker} ({reason})"}
        sell_shares = parse_qty_to_sell(raw_q, rem_shares, total_shares, qty_mode=qty_mode)

    if sell_shares <= 0:
        refresh_position_metrics(pos)
        return {"closed": False, "partial": False, "message": f"0 shares to sell for {ticker}"}

    pct_change = ((exit_price - entry) / entry) * 100.0 if entry > 0 else 0.0
    dollar_delta = (exit_price - entry) * sell_shares if entry > 0 else 0.0
    est_comm = estimate_ibkr_commission(sell_shares, exit_price)
    freed_principal = entry * sell_shares
    new_rem = max(0.0, round(rem_shares - sell_shares, 4))
    new_sold = round(sold_shares + sell_shares, 4)

    prev_exit_val = float(pos.get("exit_value_sum", 0.0) or 0.0)
    prev_exit_sh = float(pos.get("exit_shares_sum", 0.0) or 0.0)
    new_exit_val = prev_exit_val + (exit_price * sell_shares)
    new_exit_sh = prev_exit_sh + sell_shares
    avg_exit_px = (new_exit_val / new_exit_sh) if new_exit_sh > 0 else exit_price

    pos["exit_value_sum"] = round(new_exit_val, 4)
    pos["exit_shares_sum"] = round(new_exit_sh, 4)
    pos["commissions"] = round(float(pos.get("commissions", 0.0) or 0.0) + est_comm, 2)
    pos["remaining_shares"] = new_rem
    pos["sold_shares"] = new_sold
    pos["shares"] = new_rem
    pos["last_exit_qty"] = round(sell_shares, 4)
    pos["last_exit_price"] = round(exit_price, 4)
    if reason.upper() == "TRAILING_STOP":
        pos["trailing_stop"] = round(exit_price, 4)
    pos["allocated"] = round(max(0.0, float(pos.get("allocated", 0.0)) - freed_principal), 2)
    pos["realized_pnl"] = round(float(pos.get("realized_pnl", 0.0)) + dollar_delta, 2)
    orig_alloc = float(pos.get("initial_allocated", 0.0) or (entry * total_shares))
    cum_realized = float(pos.get("realized_pnl", 0.0))
    cum_unrealized = (exit_price - entry) * new_rem if entry > 0 else 0.0
    cum_total_pnl = cum_realized + cum_unrealized
    cum_total_pct = (cum_total_pnl / orig_alloc) * 100.0 if orig_alloc > 0 else pct_change
    cum_realized_pct = (cum_realized / orig_alloc) * 100.0 if orig_alloc > 0 else pct_change
    chng_val = (exit_price - entry) if entry > 0 else 0.0

    state["total_net_profit"] = round(float(state.get("total_net_profit", 0.0)) + dollar_delta, 2)
    state["total_commissions"] = round(float(state.get("total_commissions", 0.0) or 0.0) + est_comm, 2)
    state["daily_realized_pnl"] = round(float(state.get("daily_realized_pnl", 0.0)) + dollar_delta, 2)

    is_win = is_win_override if is_win_override is not None else (dollar_delta >= 0)
    sign = "+" if dollar_delta >= 0 else "-"
    pnl_str = f"{sign}${fmt_money(abs(dollar_delta))}"
    pct_str = f"{'+' if pct_change >= 0 else ''}{pct_change:.2f}%"
    color = "#00ff88" if is_win else "#ff3b5c"
    qty_tag = f" ({qty_str})" if qty_str and not is_full_exit else ""

    targets_hit_cnt = sum(1 for t in pos.get("targets", []) if t)
    dur_str = fmt_duration(pos.get("opened_at"))
    state["verdicts"].insert(
        0,
        {
            "company": pos["company"],
            "ticker": pos["ticker"],
            "type": "TP" if is_win else "SL",
            "reason": f"{reason}{qty_tag}",
            "shares": round(sell_shares, 2),
            "total_shares": round(total_shares, 2),
            "sold_shares": round(new_sold, 2),
            "remaining_shares": round(new_rem, 2),
            "last_qty": round(sell_shares, 2),
            "sizeUsd": round(orig_alloc, 2),
            "totalCostComm": round(orig_alloc + float(pos.get("commissions", 0.0) or 0.0), 2),
            "chngDollar": round(chng_val, 4),
            "chngPct": round(pct_change, 2),
            "targets_hit": targets_hit_cnt,
            "duration": dur_str,
            "entry": fmt_px(entry),
            "exit": fmt_px(exit_price),
            "avgExit": fmt_px(avg_exit_px),
            "initialSl": fmt_px(float(pos.get("initial_sl", pos.get("sl", 0.0)) or 0.0)),
            "trailSl": fmt_px(float(pos.get("trailing_stop", pos.get("sl", 0.0)) or 0.0)),
            "tradeTotalPnl": round(cum_realized, 2),
            "tradeTotalPct": round(cum_realized_pct, 2),
            "tradeCombinedPnl": round(cum_total_pnl, 2),
            "tradeCombinedPct": round(cum_total_pct, 2),
            "commission": round(float(pos.get("commissions", 0.0) or 0.0), 2),
            "chunkCommission": est_comm,
            "chunkPnl": round(dollar_delta, 2),
            "chunkPnlDollar": pnl_str,
            "chunkPct": pct_str,
            "pnlDollar": f"{'+' if cum_realized >= 0 else '-'}${fmt_money(abs(cum_realized))}",
            "profitPct": f"{'+' if cum_realized_pct >= 0 else '-'}{abs(cum_realized_pct):.2f}%",
            "isWin": cum_realized >= 0 if reason.upper() in ("SL", "TRAILING_STOP", "CLOSE", "MANUAL_CLOSE") else is_win,
            "color": "#00ff88" if (cum_realized >= 0 if reason.upper() in ("SL", "TRAILING_STOP", "CLOSE", "MANUAL_CLOSE") else is_win) else "#ff3b5c",
        },
    )
    state["verdicts"] = state["verdicts"][:200]

    fully_closed = is_full_exit or new_rem <= 0.0001
    if fully_closed:
        state["positions"].pop(idx)
        total_trade_pnl = float(pos.get("realized_pnl", 0.0))
        trade_win = total_trade_pnl >= 0
        state["total_orders"] += 1
        if trade_win:
            state["win_count"] += 1
        record_tf_stat(pos.get("timeframe", ""), total_trade_pnl, trade_win)
        add_log(
            color,
            f"[RECYCLED] {pos['ticker']} CLOSED ({reason}) {sell_shares} SH @ ${exit_price:.2f} | P&L: {pnl_str} ({pct_str}) → ${fmt_money(freed_principal + dollar_delta)} FREED",
        )
        return {"closed": True, "partial": False, "sold_shares": sell_shares, "remaining_shares": 0.0, "pnl": dollar_delta, "pct": pct_change}
    else:
        refresh_position_metrics(pos)
        add_log(
            color,
            f"[PARTIAL TP] {pos['ticker']} {reason}{qty_tag} SOLD {sell_shares} SH @ ${exit_price:.2f} | +{pnl_str} ({pct_str}) | REM {new_rem} SH",
        )
        return {"closed": False, "partial": True, "sold_shares": sell_shares, "remaining_shares": new_rem, "pnl": dollar_delta, "pct": pct_change}


@app.post("/api/positions/close")
def manual_close_position(payload: ClosePositionPayload, request: Request):
    require_auth(request)
    pos = next((p for p in state["positions"] if p["ticker"].upper() == payload.ticker.upper()), None)
    if not pos:
        raise HTTPException(status_code=404, detail=f"Position {payload.ticker} not found")
    exit_px = payload.price or float(pos.get("last_price") or pos.get("entry") or 0.0)
    rem = float(pos.get("remaining_shares", pos.get("shares", 0.0)))
    res = process_exit_event(pos["ticker"], exit_px, "MANUAL_CLOSE", qty_str="100%")
    if rem > 0:
        cmd = {
            "id": str(uuid.uuid4())[:12],
            "ts": datetime.now(NY_TZ).strftime("%H:%M:%S"),
            "action": "CLOSE",
            "ticker": pos["ticker"],
            "symbol": pos.get("symbol", pos["ticker"]),
            "timeframe": pos.get("timeframe", ""),
            "qty": "100%",
            "shares": rem,
            "price": round(exit_px, 4),
            "outside_rth": True,
        }
        state.setdefault("ibkr_queue", []).append(cmd)
        state["ibkr_queue"] = state["ibkr_queue"][-100:]
    save_state(state)
    return {"status": "closed", **res, "state": get_state(request)}


@app.post("/api/positions/close_all")
def manual_close_all(request: Request):
    require_auth(request)
    snapshot = list(state["positions"])
    closed_count = 0
    for pos in snapshot:
        exit_px = float(pos.get("last_price") or pos.get("entry") or 0.0)
        rem = float(pos.get("remaining_shares", pos.get("shares", 0.0)))
        process_exit_event(pos["ticker"], exit_px, "CLOSE", qty_str="100%")
        if rem > 0:
            cmd = {
                "id": str(uuid.uuid4())[:12],
                "ts": datetime.now(NY_TZ).strftime("%H:%M:%S"),
                "action": "CLOSE",
                "ticker": pos["ticker"],
                "symbol": pos.get("symbol", pos["ticker"]),
                "timeframe": pos.get("timeframe", ""),
                "qty": "100%",
                "shares": rem,
                "price": round(exit_px, 4),
                "outside_rth": True,
            }
            state.setdefault("ibkr_queue", []).append(cmd)
        closed_count += 1
    state["ibkr_queue"] = state["ibkr_queue"][-100:]
    add_log("#ff3b5c", f"[PANIC CLOSE ALL] LIQUIDATED {closed_count} OPEN POSITIONS")
    save_state(state)
    return {"status": "closed_all", "count": closed_count, "state": get_state(request)}


@app.post("/webhook/smuboom")
async def receive_smuboom_webhook(payload: WebhookPayload):
    if WEBHOOK_SECRET and not secrets.compare_digest(payload.secret or "", WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    roll_daily_pnl_if_needed(state)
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
    ind_label = normalize_indicator_label(payload.indicator or payload.strategy or payload.source)
    pos_key = format_pos_key(symbol, tf_label, ind_label)
    company = payload.company or symbol

    if action == "BUY":
        if state.get("duplicate_guard", True):
            dup = next((p for p in state["positions"] if p["ticker"].upper() == pos_key.upper()), None)
            if dup:
                add_log("#f5b041", f"[DUPLICATE GUARD] {pos_key} ALREADY OPEN — SKIPPED")
                save_state(state)
                return {"status": "skipped", "reason": "duplicate_position", "ticker": pos_key}

        dll = state.get("daily_loss_limit")
        if dll is not None and float(dll) > 0 and float(state.get("daily_realized_pnl", 0.0)) <= -float(dll):
            add_log("#ff3b5c", f"[DAILY LOSS LIMIT] ${fmt_money(abs(state['daily_realized_pnl']))} >= ${fmt_money(float(dll))} — {pos_key} BLOCKED")
            save_state(state)
            return {"status": "blocked", "reason": "daily_loss_limit_reached"}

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

        # STRICT RULE: NEVER invent TP/SL prices — use ONLY what the indicator sent.
        tp1 = payload.tp1
        tp2 = payload.tp2
        tp3 = payload.tp3
        sl = payload.sl if payload.sl is not None else payload.trailing_stop

        state["positions"].insert(
            0,
            {
                "company": company,
                "ticker": pos_key,
                "symbol": symbol,
                "indicator": ind_label,
                "timeframe": tf_label,
                "opened_at": datetime.now(NY_TZ).isoformat(),
                "entry": round(payload.price, 4),
                "last_price": round(payload.price, 4),
                "chng": 0.0,
                "chngPct": 0.0,
                "tp1": tp1,
                "tp2": tp2,
                "tp3": tp3,
                "sl": sl,
                "initial_sl": sl,
                "trailing_stop": payload.trailing_stop or sl,
                "total_shares": shares,
                "sold_shares": 0.0,
                "remaining_shares": shares,
                "shares": shares,
                "last_exit_qty": 0.0,
                "last_exit_price": 0.0,
                "initial_allocated": round(allocated, 2),
                "buy_commission": estimate_ibkr_commission(shares, payload.price),
                "commissions": estimate_ibkr_commission(shares, payload.price),
                "total_cost_with_comm": round(allocated + estimate_ibkr_commission(shares, payload.price), 2),
                "allocated": round(allocated, 2),
                "realized_pnl": 0.0,
                "unrealized_pnl": 0.0,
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
        buy_tif = str(state.get("buy_tif") or "").strip().upper()
        buy_gtd = str(state.get("buy_gtd_date") or "").strip()
        now_epoch = time.time()
        ttl_sec = 1800 if buy_tif == "30M" else 3600 if buy_tif == "1H" else None
        cmd = {
            "id": str(uuid.uuid4())[:12],
            "ts": datetime.now(NY_TZ).strftime("%H:%M:%S"),
            "created_at": now_epoch,
            "expires_at": (now_epoch + ttl_sec) if ttl_sec else None,
            "buy_tif": buy_tif,
            "buy_gtd_date": buy_gtd if buy_tif == "GTD" else "",
            "action": "BUY",
            "ticker": pos_key,
            "symbol": symbol,
            "indicator": ind_label,
            "timeframe": tf_label,
            "shares": shares,
            "price": round(payload.price, 4),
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

    raw_qty_in = (payload.qty or "").strip()
    if not raw_qty_in:
        msg = f"Ignored {action} {pos_key}: missing qty/% from indicator"
        add_log("#ffe600", f"[IGNORED] {msg}")
        record_cancelled_order(pos_key, symbol, ind_label, tf_label, action, "", "المؤشر لم يرسل الكمية أو النسبة", "IGNORED", 0.0, payload.price)
        save_state(state)
        return {"status": "ignored", "reason": "missing_qty_from_indicator", "ticker": pos_key}

    pos_match = next((p for p in state["positions"] if p["ticker"].upper() == pos_key.upper()), None)
    orig_total_shares = float(pos_match.get("total_shares", pos_match.get("shares", 0.0))) if pos_match else 0.0

    res = process_exit_event(
        pos_key,
        payload.price,
        action,
        qty_str=raw_qty_in,
        target_num=payload.target_num,
        qty_mode=payload.qty_mode,
    )
    if res.get("rejected"):
        add_log("#ffe600", f"[IGNORED] {res.get('message')}")
        record_cancelled_order(pos_key, symbol, ind_label, tf_label, action, raw_qty_in, str(res.get("message") or ""), "IGNORED", 0.0, payload.price)
        save_state(state)
        return {"status": "ignored", "reason": "missing_qty_from_indicator", "ticker": pos_key}

    cmd = {
        "id": str(uuid.uuid4())[:12],
        "ts": datetime.now(NY_TZ).strftime("%H:%M:%S"),
        "action": action,
        "ticker": pos_key,
        "symbol": symbol,
        "indicator": ind_label,
        "timeframe": tf_label,
        "qty": raw_qty_in,
        "qty_mode": payload.qty_mode or "original",
        "total_shares": orig_total_shares,
        "target_num": payload.target_num,
        "price": round(payload.price, 4),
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
                "opened_at": datetime.now(NY_TZ).isoformat(),
                "entry": entry,
                "last_price": entry,
                "chng": 0.0,
                "chngPct": 0.0,
                "tp1": tp1,
                "tp2": tp2,
                "tp3": tp3,
                "sl": sl,
                "total_shares": shares,
                "sold_shares": 0.0,
                "remaining_shares": shares,
                "shares": shares,
                "initial_allocated": round(allocated, 2),
                "allocated": round(allocated, 2),
                "realized_pnl": 0.0,
                "unrealized_pnl": 0.0,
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
        if is_win:
            hit_count = sum(1 for t in target_pos.get("targets", []) if t) + 1
            exit_p = round(float(target_pos["entry"]) * (1.025 * hit_count), 2)
            process_exit_event(target_pos["ticker"], exit_p, f"TP{hit_count}", qty_str="25%", target_num=hit_count, is_win_override=True)
        else:
            exit_p = round(float(target_pos["entry"]) * 0.982, 2)
            process_exit_event(target_pos["ticker"], exit_p, "SL", qty_str="100%", is_win_override=False)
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
    now_ep = time.time()
    fresh_q = []
    expired_any = False
    for c in state.get("ibkr_queue", []):
        exp = c.get("expires_at")
        if str(c.get("action") or "").upper() == "BUY" and exp and now_ep >= float(exp):
            expired_any = True
            tkr = c.get("ticker", "BUY")
            sym_c = c.get("symbol", tkr)
            ind_c = c.get("indicator", "SMU|BOOM")
            tf_c = c.get("timeframe", "")
            tif_c = c.get("buy_tif", "")
            reason_txt = f"انتهت مهلة أمر الشراء ({tif_c}) قبل التنفيذ"
            add_log("#ffe600", f"[EXPIRED {tif_c}] BUY {tkr} cancelled in queue before sending to TWS")
            record_cancelled_order(tkr, sym_c, ind_c, tf_c, "BUY", str(c.get("shares") or ""), reason_txt, "EXPIRED", 0.0, float(c.get("price") or 0.0))
            # Remove phantom un-filled position from dashboard if still untouched
            state["positions"] = [p for p in state["positions"] if not (p.get("ticker", "").upper() == tkr.upper() and float(p.get("sold_shares", 0.0)) == 0.0)]
        else:
            fresh_q.append(c)
    if expired_any:
        state["ibkr_queue"] = fresh_q
        save_state(state)
    return {"commands": list(fresh_q), "bridge": bridge}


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
    st_low = (payload.status or "").strip().lower()
    if st_low in ("error", "expired", "cancelled", "inactive", "rejected"):
        tag = "EXPIRED" if st_low == "expired" else "REJECTED" if st_low in ("error", "rejected", "inactive") else "CANCELLED"
        color = "#ffe600" if tag == "EXPIRED" else "#ff3b5c"
        add_log(color, f"[IBKR {tag}] {act} {sym}: {payload.message or payload.status}")
        if cmd:
            record_cancelled_order(
                sym,
                cmd.get("symbol", sym),
                cmd.get("indicator", "SMU|BOOM"),
                cmd.get("timeframe", ""),
                act,
                str(cmd.get("shares") or cmd.get("qty") or ""),
                payload.message or payload.status,
                tag,
                float(payload.filled_qty or 0.0),
                float(payload.avg_price or cmd.get("price") or 0.0),
            )
            if act == "BUY":
                filled_sh = float(payload.filled_qty or 0.0)
                if filled_sh <= 0:
                    # Revert phantom BUY that IBKR rejected or expired unfilled
                    state["positions"] = [p for p in state["positions"] if p.get("ticker", "").upper() != sym.upper()]
                else:
                    # Partial fill before expiry — sync actual filled shares!
                    for p in state["positions"]:
                        if p.get("ticker", "").upper() == sym.upper():
                            p["total_shares"] = round(filled_sh, 4)
                            p["remaining_shares"] = round(filled_sh, 4)
                            p["shares"] = round(filled_sh, 4)
                            if payload.avg_price and payload.avg_price > 0:
                                p["entry"] = round(float(payload.avg_price), 4)
                            p["initial_allocated"] = round(filled_sh * float(p.get("entry", 0.0)), 2)
                            p["allocated"] = p["initial_allocated"]
                            refresh_position_metrics(p)
                            break
    else:
        oid = f"#{payload.order_id}" if payload.order_id else ""
        qty_txt = f"{payload.filled_qty} SH" if payload.filled_qty else ""
        px_txt = f"@ ${payload.avg_price:.2f}" if payload.avg_price else ""
        add_log("#00ff88", f"[IBKR {payload.mode}] {act} {sym} {qty_txt} {px_txt} {oid} ({payload.status.upper()})".strip())
    save_state(state)
    return {"ok": True, "remaining": len(state["ibkr_queue"])}



import urllib.request

def _fetch_yahoo_live_price(symbol: str) -> Optional[float]:
    try:
        sym = symbol.strip().upper().replace(".", "-")
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1m&range=1d&includePrePost=true"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        meta = data.get("chart", {}).get("result", [{}])[0].get("meta", {})
        px = meta.get("regularMarketPrice") or meta.get("chartPreviousClose")
        if px is not None and float(px) > 0:
            return round(float(px), 4)
    except Exception:
        return None
    return None

def _live_quote_loop() -> None:
    while True:
        try:
            if state.get("is_running") and state.get("positions"):
                symbols = list({str(p.get("symbol") or "").strip().upper() for p in state["positions"] if p.get("symbol")})
                quotes = {}
                for sym in symbols[:25]:
                    px = _fetch_yahoo_live_price(sym)
                    if px:
                        quotes[sym] = px
                if quotes:
                    for pos in list(state.get("positions", [])):
                        sym = str(pos.get("symbol") or "").strip().upper()
                        if sym in quotes:
                            pos["last_price"] = quotes[sym]
                            refresh_position_metrics(pos)
        except Exception:
            pass
        time.sleep(3)

threading.Thread(target=_live_quote_loop, daemon=True).start()


import urllib.parse

_MARKET_INDICES_DEFS = [
    ("vix", "VIX", "^VIX"),
    ("nasdaq", "NASDAQ", "^IXIC"),
    ("sp500", "S&P 500", "^GSPC"),
    ("dow", "DOW", "^DJI"),
    ("gold", "GOLD", "GC=F"),
    ("oil", "OIL", "CL=F"),
    ("tasi", "TASI", "^TASI.SR"),
]
_market_indices_lock = threading.Lock()
_market_indices_cache = {
    "ts": 0.0,
    "updated_at": "",
    "items": [],
}


def _fetch_yahoo_index_quote(symbol: str) -> Optional[dict]:
    try:
        encoded = urllib.parse.quote(symbol, safe="")
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=5m&range=1d&includePrePost=false"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        meta = data.get("chart", {}).get("result", [{}])[0].get("meta", {})
        px = meta.get("regularMarketPrice")
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        if px is None or float(px) <= 0:
            return None
        px_f = float(px)
        prev_f = float(prev) if prev and float(prev) > 0 else px_f
        chg_pct = ((px_f - prev_f) / prev_f) * 100.0 if prev_f > 0 else 0.0
        return {
            "price": round(px_f, 2),
            "prev_close": round(prev_f, 2),
            "change_pct": round(chg_pct, 2),
        }
    except Exception:
        return None


def _refresh_market_indices(force: bool = False) -> dict:
    now = time.time()
    with _market_indices_lock:
        if not force and _market_indices_cache["items"] and (now - _market_indices_cache["ts"]) < 45.0:
            return {
                "ok": True,
                "cached": True,
                "delayed_note": "DELAYED ~15M",
                "updated_at": _market_indices_cache["updated_at"],
                "items": list(_market_indices_cache["items"]),
            }
    fresh = []
    for key, label, sym in _MARKET_INDICES_DEFS:
        q = _fetch_yahoo_index_quote(sym)
        if q is not None:
            fresh.append({
                "key": key,
                "label": label,
                "symbol": sym,
                "price": q["price"],
                "change_pct": q["change_pct"],
            })
    with _market_indices_lock:
        if fresh:
            _market_indices_cache["ts"] = now
            _market_indices_cache["updated_at"] = datetime.now(NY_TZ).strftime("%H:%M:%S ET")
            _market_indices_cache["items"] = fresh
        return {
            "ok": bool(_market_indices_cache["items"]),
            "cached": not bool(fresh),
            "delayed_note": "DELAYED ~15M",
            "updated_at": _market_indices_cache["updated_at"],
            "items": list(_market_indices_cache["items"]),
        }


@app.get("/api/market_indices")
def get_market_indices():
    return _refresh_market_indices(force=False)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
