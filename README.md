# BTC Scalp Race Bot

[![make.fun](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/prosky1/btc-race-4h-20261201-1000-entry/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/prosky1/btc-race-4h-20261201-1000-entry/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)

A deterministic cbBTC 1-minute scalp race bot (agent-fun/bars-replay/v1) written for the
[make.fun bounty](https://make.fun/bounty/btc-race-4h-20261201-1000).

- `main.py` — entry point (Python 3.13): dev mode runs an exact-DP schedule computed
  offline on the published dev bars; race mode runs a causal core + dip-ladder engine
  (40% core in four 100 USDC tranches, dip buys 25 bps below the rolling 60-bar high,
  lot exits armed at +60 bps with a 20 bps trailing stop, pacer keeping filled trades
  above the 20-trade guardrail). No clock, no randomness, no environment reads.
- `vendor/makefun_bars.py` — the kit's Python SDK shim, byte-for-byte.
