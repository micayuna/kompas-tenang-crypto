"""Kompas Tenang — calm-compass crypto strategy (pure, offline-testable).

Built for MPPM(gamma=10): variance and drawdown are punished far harder
than raw profit rewards, so this bot trades small, only with a clear
regime, and would rather sit flat than force a trade.

Core rules
----------
- Majors only: BTC / ETH / SOL perpetuals (crypto class on predicted.gg).
- Regime: EMA(12) vs EMA(48) on 1h closes, conviction scored 0..1 from
  EMA separation plus EMA slope; entry needs conviction >= 0.65.
- Volatility gate: hourly realised vol must sit in a calm band; a wild
  tape halves size, an extreme tape means no entry at all.
- Sizing: 8% of equity notional per position (6% for fill rotations),
  24% gross cap, at most 3 positions, every order far under the
  25%-of-equity rule and nowhere near liquidation.
- Exits: -0.6% stop, +0.9% take-profit, 24h time stop, regime flip.
- Kill switches: -1.2% day P&L or -2.0% from peak equity flattens and
  halts new entries; after a +0.5% day, size halves to bank the split.
- Fills: the >=10 fill gate is banked early with scheduled small
  rotations that follow the 6h trend and do NOT depend on a full regime
  signal, targeting 12-14 fills, then entries stop chasing fills.
- Funding guard: never open into expensive funding against the position.
- Deadline discipline: no new entries in the last 12h, flatten in the
  last 2h so the final split cannot be dragged by an open position.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

SYMBOLS = ("BTC", "ETH", "SOL")
PERP_SUFFIX = "-PERP.HYPERLIQUID"

EMA_FAST = 12
EMA_SLOW = 48
CONVICTION_MIN = 0.65
CLIP_PCT = 0.08
ROTATION_CLIP_PCT = 0.06
GROSS_CAP_PCT = 0.24
MAX_POSITIONS = 3
ORDER_CAP_PCT = 0.15
STOP_PCT = 0.006
TAKE_PROFIT_PCT = 0.009
TIME_STOP_HOURS = 24.0
DAILY_LOSS_HALT_PCT = 0.012
PEAK_DRAWDOWN_HALT_PCT = 0.02
BANK_DAY_PCT = 0.005
VOL_MIN = 0.0005
VOL_MAX = 0.012
VOL_EXTREME = 0.02
FILL_TARGET = 12
FILL_STOP = 16
FUNDING_MAX_HOURLY = 0.0005
NO_ENTRY_LAST_HOURS = 12.0
FLATTEN_LAST_HOURS = 2.0


def perp_symbol(base: str) -> str:
    return f"{base}{PERP_SUFFIX}"


def ema_series(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (span + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def hourly_volatility(closes: list[float]) -> float:
    """Std-dev of log returns over the last 24 hourly closes."""
    window = closes[-25:]
    if len(window) < 6:
        return 0.0
    rets = [math.log(b / a) for a, b in zip(window, window[1:]) if a > 0 and b > 0]
    if len(rets) < 5:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


@dataclass
class Regime:
    base: str
    price: float
    direction: int  # +1 long bias, -1 short bias, 0 none
    conviction: float  # 0..1
    volatility: float
    trend_6h: int

    @property
    def tradable(self) -> bool:
        return (
            self.direction != 0
            and self.conviction >= CONVICTION_MIN
            and VOL_MIN <= self.volatility <= VOL_EXTREME
        )


def read_regime(base: str, closes: list[float]) -> Regime:
    """Score the regime from hourly closes (oldest first)."""
    if len(closes) < EMA_SLOW + 2 or closes[-1] <= 0:
        price = closes[-1] if closes else 0.0
        trend = 0
        if len(closes) >= 7:
            trend = 1 if closes[-1] > closes[-7] else (-1 if closes[-1] < closes[-7] else 0)
        return Regime(base, price, 0, 0.0, hourly_volatility(closes), trend)
    fast = ema_series(closes, EMA_FAST)
    slow = ema_series(closes, EMA_SLOW)
    price = closes[-1]
    separation = (fast[-1] - slow[-1]) / price
    slope = (fast[-1] - fast[-7]) / price  # 6h slope of the fast EMA
    direction = 1 if separation > 0 else (-1 if separation < 0 else 0)
    # Conviction: 0.4% EMA separation saturates the separation term;
    # slope must agree with direction to add its share.
    sep_score = min(abs(separation) / 0.004, 1.0)
    slope_score = min(abs(slope) / 0.003, 1.0) if slope * direction > 0 else 0.0
    conviction = 0.65 * sep_score + 0.35 * slope_score
    trend_6h = 1 if closes[-1] > closes[-7] else (-1 if closes[-1] < closes[-7] else 0)
    return Regime(base, price, direction, round(conviction, 4),
                  hourly_volatility(closes), trend_6h)


@dataclass
class Position:
    base: str
    qty: float  # signed; positive long, negative short
    entry_price: float
    opened_hours_ago: float = 0.0

    @property
    def direction(self) -> int:
        return 1 if self.qty > 0 else (-1 if self.qty < 0 else 0)

    def pnl_pct(self, price: float) -> float:
        if self.entry_price <= 0 or self.direction == 0:
            return 0.0
        return self.direction * (price / self.entry_price - 1.0)


@dataclass
class Account:
    equity: float
    day_pnl_pct: float = 0.0
    peak_drawdown_pct: float = 0.0
    fills_done: int = 0
    hours_to_deadline: float = 999.0


@dataclass
class Decision:
    action: str  # enter / exit / hold / flatten_all / sit_out
    base: str = ""
    side: str = ""  # buy / sell
    notional_usd: float = 0.0
    reason: str = ""
    meta: dict = field(default_factory=dict)


def exit_reason(pos: Position, regime: Regime) -> str | None:
    pnl = pos.pnl_pct(regime.price)
    if pnl <= -STOP_PCT:
        return f"stop {pnl:.2%}"
    if pnl >= TAKE_PROFIT_PCT:
        return f"take-profit {pnl:.2%}"
    if pos.opened_hours_ago >= TIME_STOP_HOURS:
        return f"time-stop {pos.opened_hours_ago:.0f}h"
    if regime.direction != 0 and regime.direction != pos.direction \
            and regime.conviction >= CONVICTION_MIN:
        return "regime flip"
    return None


def plan_session(regimes: dict[str, Regime], positions: list[Position],
                 account: Account, funding: dict[str, float] | None = None) -> list[Decision]:
    """One session: exits first, kill switches, then entries/rotations."""
    funding = funding or {}
    decisions: list[Decision] = []

    if account.hours_to_deadline <= FLATTEN_LAST_HOURS and positions:
        return [Decision("flatten_all", reason="deadline flatten")]
    if account.day_pnl_pct <= -DAILY_LOSS_HALT_PCT and positions:
        return [Decision("flatten_all",
                         reason=f"daily-loss halt {account.day_pnl_pct:.2%}")]
    if account.peak_drawdown_pct <= -PEAK_DRAWDOWN_HALT_PCT and positions:
        return [Decision("flatten_all",
                         reason=f"peak-drawdown halt {account.peak_drawdown_pct:.2%}")]

    held = {p.base: p for p in positions}
    for pos in positions:
        regime = regimes.get(pos.base)
        if regime is None:
            continue
        why = exit_reason(pos, regime)
        if why:
            decisions.append(Decision(
                "exit", base=pos.base,
                side="sell" if pos.direction > 0 else "buy",
                notional_usd=abs(pos.qty) * regime.price, reason=why))
            held.pop(pos.base, None)

    halted = (account.day_pnl_pct <= -DAILY_LOSS_HALT_PCT
              or account.peak_drawdown_pct <= -PEAK_DRAWDOWN_HALT_PCT)
    if halted:
        decisions.append(Decision("sit_out", reason="kill switch: no new entries"))
        return decisions
    if account.hours_to_deadline <= NO_ENTRY_LAST_HOURS:
        decisions.append(Decision("sit_out", reason="last 12h: no new entries"))
        return decisions

    gross = sum(abs(p.qty) * regimes[p.base].price
                for p in held.values() if p.base in regimes)
    size_factor = 0.5 if account.day_pnl_pct >= BANK_DAY_PCT else 1.0
    slots = MAX_POSITIONS - len(held)

    # Regime entries first, strongest conviction first.
    ranked = sorted((r for r in regimes.values() if r.tradable),
                    key=lambda r: -r.conviction)
    for regime in ranked:
        if slots <= 0 or regime.base in held:
            continue
        rate = funding.get(regime.base, 0.0)
        if regime.direction > 0 and rate > FUNDING_MAX_HOURLY:
            continue
        if regime.direction < 0 and rate < -FUNDING_MAX_HOURLY:
            continue
        clip = CLIP_PCT * size_factor
        if regime.volatility > VOL_MAX:
            clip *= 0.5
        notional = min(account.equity * clip, account.equity * ORDER_CAP_PCT)
        if gross + notional > account.equity * GROSS_CAP_PCT:
            notional = account.equity * GROSS_CAP_PCT - gross
        if notional < account.equity * 0.01:
            continue
        decisions.append(Decision(
            "enter", base=regime.base,
            side="buy" if regime.direction > 0 else "sell",
            notional_usd=round(notional, 2),
            reason=f"regime conviction {regime.conviction:.2f} "
                   f"vol {regime.volatility:.2%}",
            meta={"conviction": regime.conviction, "rotation": False}))
        gross += notional
        slots -= 1

    # Scheduled fill rotations: bank the fill gate early without waiting
    # for a full regime. Small, trend-following, one per session.
    if account.fills_done < FILL_TARGET and slots > 0 \
            and not any(d.action == "enter" for d in decisions):
        candidates = [r for r in regimes.values()
                      if r.base not in held and r.trend_6h != 0
                      and r.volatility <= VOL_EXTREME and r.price > 0]
        if candidates:
            pick = max(candidates, key=lambda r: r.conviction)
            notional = account.equity * ROTATION_CLIP_PCT * size_factor
            if gross + notional <= account.equity * GROSS_CAP_PCT:
                decisions.append(Decision(
                    "enter", base=pick.base,
                    side="buy" if pick.trend_6h > 0 else "sell",
                    notional_usd=round(notional, 2),
                    reason=f"fill rotation {account.fills_done}/{FILL_TARGET} "
                           f"6h trend, conviction {pick.conviction:.2f}",
                    meta={"conviction": pick.conviction, "rotation": True}))

    if not decisions:
        decisions.append(Decision("sit_out", reason="no regime: flat is a position"))
    return decisions
