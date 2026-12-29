"""Kompas Tenang session runner.

Dry-run by default. Live only with --live and PREDICTED_API_KEY in the
environment (injected from the secure vault by the operator; the key is
never written to disk, log or repo). Every race order is tagged
mf1.<commit8>.<n> with a persistent monotonic counter; the counter is
persisted BEFORE an order is sent, and fills/positions are always
verified back from the API — a sent request is never treated as proof.

Prices/regimes come from Hyperliquid public 1h candles (the same venue
the PERP instruments track); account, positions and orders go through
https://api.predicted.gg. Crypto class only, ever.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot.strategy import (Account, Position, SYMBOLS, perp_symbol,
                          plan_session, read_regime)

API = "https://api.predicted.gg"
HL = "https://api.hyperliquid.xyz/info"
DEADLINE = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
COMMIT8 = os.environ.get("KOMPAS_COMMIT8", "00000000")


def http_json(url: str, key: str | None = None, method: str = "GET",
              body: dict | None = None) -> dict | list:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())


def hourly_closes(base: str, hours: int = 96) -> list[float]:
    end = int(time.time() * 1000)
    start = end - hours * 3600 * 1000
    rows = http_json(HL, method="POST", body={
        "type": "candleSnapshot",
        "req": {"coin": base, "interval": "1h",
                "startTime": start, "endTime": end}})
    return [float(r["c"]) for r in rows if float(r.get("c", 0)) > 0]


def funding_rates() -> dict[str, float]:
    try:
        meta, ctxs = http_json(HL, method="POST",
                               body={"type": "metaAndAssetCtxs"})
        names = [u["name"] for u in meta["universe"]]
        return {n: float(c.get("funding", 0.0))
                for n, c in zip(names, ctxs) if n in SYMBOLS}
    except Exception:
        return {}


def state_path() -> str:
    env = os.environ.get("KOMPAS_TENANG_STATE")
    if env:
        return env
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
    return here if os.access(os.path.dirname(here), os.W_OK) else "/tmp/kompas-tenang-state.json"


def load_state() -> dict:
    try:
        with open(state_path()) as fh:
            return json.load(fh)
    except Exception:
        return {"counter": 0, "peak_equity": 0.0, "day": "", "day_start_equity": 0.0,
                "opened": {}}


def save_state(state: dict) -> bool:
    try:
        with open(state_path(), "w") as fh:
            json.dump(state, fh)
        return True
    except Exception as exc:
        print(f"warn: state write failed: {exc}")
        return False


def parse_positions(raw) -> list[Position]:
    rows = raw.get("positions", raw) if isinstance(raw, dict) else raw
    out = []
    for r in rows or []:
        symbol = str(r.get("symbol", ""))
        base = symbol.split("-")[0]
        qty = float(r.get("qty", r.get("quantity", r.get("size", 0))) or 0)
        if str(r.get("side", "")).lower() == "short" and qty > 0:
            qty = -qty
        entry = float(r.get("entry_price", r.get("avg_entry_price",
                        r.get("average_price", 0))) or 0)
        if base in SYMBOLS and qty != 0:
            out.append(Position(base, qty, entry))
    return out


def equity_of(raw) -> float:
    if isinstance(raw, dict):
        for k in ("equity", "account_equity", "balance", "cash"):
            if raw.get(k) is not None:
                return float(raw[k])
    return 0.0


def run(live: bool) -> int:
    key = os.environ.get("PREDICTED_API_KEY", "")
    if live and not key:
        print("refusing --live without PREDICTED_API_KEY in env")
        return 2
    state = load_state()
    now = datetime.now(timezone.utc)
    hours_left = (DEADLINE - now).total_seconds() / 3600.0

    regimes = {}
    for base in SYMBOLS:
        closes = hourly_closes(base)
        regimes[base] = read_regime(base, closes)
        r = regimes[base]
        print(f"{base}: price={r.price:.4f} dir={r.direction:+d} "
              f"conviction={r.conviction:.2f} vol={r.volatility:.2%} "
              f"trend6h={r.trend_6h:+d} tradable={r.tradable}")

    equity, positions, fills = 100000.0, [], state.get("fills_done", 0)
    if key:
        equity = equity_of(http_json(f"{API}/v1/account", key)) or equity
        positions = parse_positions(http_json(f"{API}/v1/positions", key))
    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"], state["day_start_equity"] = today, equity
    state["peak_equity"] = max(state.get("peak_equity", 0.0), equity)
    day_pnl = (equity / state["day_start_equity"] - 1.0) if state["day_start_equity"] else 0.0
    peak_dd = (equity / state["peak_equity"] - 1.0) if state["peak_equity"] else 0.0
    for pos in positions:
        opened = state.get("opened", {}).get(pos.base)
        if opened:
            pos.opened_hours_ago = (now.timestamp() - opened) / 3600.0

    account = Account(equity=equity, day_pnl_pct=day_pnl,
                      peak_drawdown_pct=peak_dd, fills_done=fills,
                      hours_to_deadline=hours_left)
    print(f"equity={equity:.2f} day_pnl={day_pnl:.2%} peak_dd={peak_dd:.2%} "
          f"fills={fills} positions={[(p.base, p.qty) for p in positions]} "
          f"hours_to_deadline={hours_left:.1f} live={live}")

    decisions = plan_session(regimes, positions, account, funding_rates())
    for d in decisions:
        print(f"decision: {d.action} {d.base} {d.side} "
              f"${d.notional_usd:.2f} — {d.reason}")
        if not live or d.action not in ("enter", "exit", "flatten_all"):
            continue
        targets = positions if d.action == "flatten_all" else None
        orders = []
        if targets is not None:
            for p in targets:
                orders.append((p.base, "sell" if p.qty > 0 else "buy",
                               abs(p.qty)))
        elif d.action == "exit":
            pos = next(p for p in positions if p.base == d.base)
            orders.append((d.base, d.side, abs(pos.qty)))
        else:
            orders.append((d.base, d.side,
                           d.notional_usd / regimes[d.base].price))
        for base, side, qty in orders:
            state["counter"] = int(state.get("counter", 0)) + 1
            tag = f"mf1.{COMMIT8}.{state['counter']}"
            if not save_state(state):
                print(f"skip {tag}: counter not persisted")
                continue
            body = {"symbol": perp_symbol(base), "asset_class": "crypto",
                    "side": side, "type": "market", "qty": round(qty, 6),
                    "client_order_id": tag}
            try:
                resp = http_json(f"{API}/v1/orders", key, "POST", body)
                print(f"sent {tag} {body['symbol']} {side} qty={qty:.6f} "
                      f"-> {json.dumps(resp)[:200]}")
                if d.action == "enter":
                    state.setdefault("opened", {})[base] = now.timestamp()
                else:
                    state.get("opened", {}).pop(base, None)
            except Exception as exc:
                print(f"order {tag} failed: {exc} (verify from API next session)")

    if key:  # verify from API, never from requests sent
        after = parse_positions(http_json(f"{API}/v1/positions", key))
        print(f"verified positions: {[(p.base, p.qty) for p in after]}")
        print(f"verified equity: {equity_of(http_json(f'{API}/v1/account', key)):.2f}")
    save_state(state)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args()
    raise SystemExit(run(live=args.live))
