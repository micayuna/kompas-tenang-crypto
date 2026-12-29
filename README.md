# kompas-tenang-crypto

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/micayuna/kompas-tenang-crypto/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/micayuna/kompas-tenang-crypto/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

**Kompas Tenang** ("calm compass") — a small-clip crypto bot for
predicted.gg, built for MPPM gamma=10 scoring where variance and
drawdown are punished far harder than raw profit rewards. The goal is
a gentle, steadily rising equity curve that beats cash, not a hero
trade. Flat is a position.

## Strategy

- **Majors only**: BTC / ETH / SOL perpetuals
  (`<BASE>-PERP.HYPERLIQUID`, asset_class `crypto` — nothing else,
  ever, so the purity gate cannot trip).
- **Regime compass**: EMA(12) vs EMA(48) on 1h closes; conviction
  0..1 from EMA separation plus slope agreement; entry needs
  conviction >= 0.65. No regime, no trade.
- **Volatility gate**: hourly realised vol must sit in a calm band;
  a wild tape halves size, an extreme tape stands aside.
- **Small clips**: 8% of equity notional per position, 24% gross
  cap, max 3 positions, every order far under the 25%-of-equity
  rule and nowhere near liquidation (one liquidation = -100).
- **Tight exits**: -0.6% stop, +0.9% take-profit, 24h time stop,
  regime-flip exit.
- **Kill switches**: -1.2% day P&L or -2.0% from peak equity
  flattens and halts; after a +0.5% day, size halves to bank the
  daily split instead of giving it back.
- **Funding guard**: never open into expensive hourly funding
  against the position.
- **Fills banked early**: scheduled 6% rotations follow the 6h
  trend and do not wait for a full regime, targeting 12-14 fills so
  the >=10 gate clears in the first days; then fill-chasing stops.
- **Deadline discipline**: no new entries in the last 12h, flatten
  in the last 2h before 5 Jan 2027 04:54 WIB.
- Every order tagged `mf1.<commit8>.<n>` with a persistent
  idempotent counter persisted before sending; fills and positions
  always verified back from the API.

## Run it

```sh
python3 tests/test_strategy.py   # offline unit tests
python3 bot/run_bot.py --once    # dry-run (default, public prices)
# live: PREDICTED_API_KEY from the secure vault, never committed
python3 bot/run_bot.py --once --live
```

State (order counter, peak/day equity, open times) path:
`KOMPAS_TENANG_STATE` env override wins — the live operator points it
at a persistent writable file so the idempotent counter survives
sessions. `main.py` is the make.fun sandbox entrypoint: it copies
the bind receipt `PREDICTED.json` to `/output/` byte-identical and
refuses nothing else; live trading only ever starts via
`bot/run_bot.py --live` with the key injected from the vault.

## Session rhythm

Sessions run roughly every six hours. Each reconciles equity,
positions and fills from the API before deciding, and verifies them
again after any order. On timeout or crash the next session checks
positions and queued orders before any retry — never a blind restart.
