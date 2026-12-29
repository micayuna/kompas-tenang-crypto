"""Offline unit tests for Kompas Tenang. Run: python3 tests/test_strategy.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot.strategy import (Account, Position, exit_reason, hourly_volatility,
                          perp_symbol, plan_session, read_regime)

PASS = 0


def check(name, cond):
    global PASS
    assert cond, f"FAIL {name}"
    PASS += 1
    print(f"ok {name}")


def trending(start=100.0, step=0.0012, n=96, wiggle=0.0008):
    out, p = [], start
    for i in range(n):
        p *= (1 + step + (wiggle if i % 2 else -wiggle))
        out.append(p)
    return out


def flat(n=96):
    return [100.0 + (0.05 if i % 2 else -0.05) for i in range(n)]


# 1. Strong uptrend reads long with high conviction.
r = read_regime("BTC", trending())
check("uptrend long", r.direction == 1 and r.conviction >= 0.65)

# 2. Downtrend reads short.
r = read_regime("ETH", trending(step=-0.0012))
check("downtrend short", r.direction == -1 and r.conviction >= 0.65)

# 3. Flat tape: no tradable regime.
r = read_regime("SOL", flat())
check("flat not tradable", not r.tradable)

# 4. Short history never trades on regime.
r = read_regime("BTC", trending(n=20))
check("short history safe", r.conviction == 0.0 and not r.tradable)

# 5. Volatility measures wiggle.
check("vol positive", hourly_volatility(trending()) > 0)

# 6. Symbol format.
check("perp symbol", perp_symbol("BTC") == "BTC-PERP.HYPERLIQUID")

acct = Account(equity=100000.0, fills_done=14)
regimes = {b: read_regime(b, trending()) for b in ("BTC", "ETH", "SOL")}

# 7. Regime entries respect clip + gross cap + order cap.
ds = plan_session(regimes, [], acct)
enters = [d for d in ds if d.action == "enter"]
check("entries exist", len(enters) >= 1)
check("clip <= 8%", all(d.notional_usd <= 8000.01 for d in enters))
check("gross <= 24%", sum(d.notional_usd for d in enters) <= 24000.01)

# 8. Daily-loss halt flattens and blocks entries.
pos = [Position("BTC", 0.05, regimes["BTC"].price)]
ds = plan_session(regimes, pos, Account(100000.0, day_pnl_pct=-0.02, fills_done=14))
check("daily halt flatten", ds[0].action == "flatten_all")
ds = plan_session(regimes, [], Account(100000.0, day_pnl_pct=-0.02, fills_done=14))
check("daily halt no entry", not any(d.action == "enter" for d in ds))

# 9. Stop / TP / time-stop exits.
entry = regimes["BTC"].price
check("stop exit", exit_reason(Position("BTC", 0.05, entry * 1.01), regimes["BTC"]))
check("tp exit", exit_reason(Position("BTC", 0.05, entry * 0.99), regimes["BTC"]))
check("time exit", exit_reason(
    Position("BTC", 0.05, entry, opened_hours_ago=30), regimes["BTC"]))

# 10. Fill rotation fires when fills are short and no regime entry does.
flat_regimes = {b: read_regime(b, trending(step=0.0002, wiggle=0.0004))
                for b in ("BTC", "ETH", "SOL")}
ds = plan_session(flat_regimes, [], Account(100000.0, fills_done=3))
rot = [d for d in ds if d.action == "enter" and d.meta.get("rotation")]
check("rotation banks fills", len(rot) == 1 and rot[0].notional_usd <= 6000.01)

# 11. No rotation once fills are banked.
ds = plan_session(flat_regimes, [], Account(100000.0, fills_done=14))
check("no rotation after target",
      not any(d.meta.get("rotation") for d in ds if d.action == "enter"))

# 12. Funding guard blocks expensive longs.
ds = plan_session(regimes, [], acct, funding={"BTC": 0.01, "ETH": 0.01, "SOL": 0.01})
check("funding guard", not any(d.action == "enter" for d in ds))

# 13. Deadline: no entries last 12h, flatten last 2h.
ds = plan_session(regimes, [], Account(100000.0, fills_done=14, hours_to_deadline=6))
check("last-12h sit out", not any(d.action == "enter" for d in ds))
ds = plan_session(regimes, pos, Account(100000.0, fills_done=14, hours_to_deadline=1))
check("last-2h flatten", ds[0].action == "flatten_all")

# 14. Banked day halves size.
ds = plan_session(regimes, [], Account(100000.0, day_pnl_pct=0.01, fills_done=14))
check("bank day half clip",
      all(d.notional_usd <= 4000.01 for d in ds if d.action == "enter"))

print(f"\n{PASS} checks passed")
