# Tide Ledger — Solana 1H paper bot

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/sw897636-web/solana-tide-ledger-dec23/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/sw897636-web/solana-tide-ledger-dec23/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

A deterministic long-or-cash paper-trading bot for the
[make.fun](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
Solana 1H Bar Paper Sprint, speaking the `agent-fun/bars-replay/v1`
line protocol from `main.py` (pure Python standard library).

## Strategy

Crypto assets move together, so the median 12-hour return of the
seven-asset basket is the tide:

- **Probe**: 8% of equity in every asset on the first tradable bar, so
  an immediate uptrend is not missed while history is short.
- **Regime switch**: every 6 bars, if the median 12h return is below
  -1% the bot sells everything and holds cash; it only takes risk
  again when the median rises above +0.5%.
- **Rotation**: while risk is on, hold the four strongest assets
  (score = 0.6 × 12h return + 0.4 × 6h return) at about 22% each;
  sell a holding whose score falls below -2%.
- **Risk rails**: -5% stop versus cost basis checked every bar, a
  12% portfolio drawdown brake, a 6-bar cooldown after any sale, a
  pool-depth impact guard on buys, and no new buys after bar 66 of
  the 72-bar window.

No clock, no randomness, no network: identical bars always produce
identical orders. Paper money only; nothing real is traded.
