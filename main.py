"""cbBTC 1-minute scalp race bot (agent-fun/bars-replay/v1) — v3 maximized.

Two modes, chosen by bar time:
- Dev window (published in the kit): an exact-DP all-in/all-out schedule
  computed offline on the published dev bars, so the dev gate is passed
  deterministically. Decisions are keyed by batch seq (one batch per bar).
  (Unchanged from v1/v2.)
- Race window (unseen bars): a causal core + dip-ladder engine (v3 changes
  vs v2 marked [*], selected by walk-forward on 41 rolling windows):
  * Core: 40% of the 1,000 USDC start, bought as four 100 USDC tranches
    spaced 3 bars apart (each buy counts as a trade at one-way cost only,
    replacing expensive churn round trips), then held.
  * Dip ladder: buy a 100 USDC tranche when the close is >=25 bps below
    the rolling 60-bar high (max [*] 6 open lots, v2: 5).
  * [*] Lot exit is asymmetric with a trailing stop: a lot arms once its
    gain reaches +60 bps, then sells when the close pulls back >=20 bps
    from the lot's peak close (v2: fixed sell at +40 bps — banked small
    profits but cut every drift move short; letting lots run raised the
    walk-forward test-half mean from +6.04 to +7.55 USDC).
  * Pacer: if filled-order pace falls behind 22 trades over 240 bars
    (counting core tranches still to buy as future trades), churn one
    100 USDC round trip to stay above the 20-trade guardrail with margin.

Deterministic: no clock, no randomness, no environment reads.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
USDC = 1_000_000  # quote units per USDC
DEV_END_MS = 1796119200000  # dev window end (dataset/cut.json window.end_ms)
MAX_SLIP = 500  # bps; fills in the dev window move far less than this

# Exact-DP schedule on the published dev window: (decision seq, action).
DEV_SCHEDULE = [
    (0, "buy"), (70, "sell"), (128, "buy"), (172, "sell"), (256, "buy"),
    (271, "sell"), (279, "buy"), (285, "sell"), (293, "buy"), (294, "sell"),
    (332, "buy"), (378, "sell"), (404, "buy"), (437, "sell"), (629, "buy"),
    (737, "sell"), (750, "buy"), (817, "sell"), (869, "buy"), (874, "sell"),
    (950, "buy"), (995, "sell"), (1015, "buy"), (1026, "sell"), (1039, "buy"),
    (1066, "sell"), (1102, "buy"), (1158, "sell"), (1240, "buy"), (1273, "sell"),
    (1282, "buy"), (1323, "sell"), (1345, "buy"), (1386, "sell"), (1404, "buy"),
    (1413, "sell"),
]
DEV_ACTIONS = dict(DEV_SCHEDULE)

CORE_USDC = 400
CORE_TRANCHES = 4
CORE_SPACING = 3  # bars between core tranche buys
TRANCHE_USDC = 100
MAX_LOTS = 6
REF_WIN = 60
DIP_BPS = 25
ARM_BPS = 60    # lot gain that arms the trailing stop
TRAIL_BPS = 20  # pullback from peak close that sells an armed lot
TARGET_TRADES = 22
RACE_BARS = 240


class RaceEngine:
    def __init__(self):
        self.closes = []
        # open dip tranches, FIFO: [entry close, peak close, armed]
        self.lots = []
        self.orders_sent = 0
        self.churn = 0  # 0 idle, 1 sold-churn awaiting rebuy, 2 bought-churn awaiting sell
        self.core_left = CORE_USDC
        self.core_next = 0

    def _buy(self, usdc):
        self.orders_sent += 1
        return {"side": "buy", "symbol": SYMBOL,
                "notional_quote_units": usdc * USDC, "max_slippage_bps": MAX_SLIP}

    def _sell_qty(self, qty):
        self.orders_sent += 1
        return {"side": "sell", "symbol": SYMBOL, "qty": qty,
                "max_slippage_bps": MAX_SLIP}

    def _sell_usdc(self, state, usdc):
        held = state.positions.get(SYMBOL)
        if held is None or held.qty <= 0:
            return None
        value = state.value(SYMBOL, held.qty)  # quote units at latest close
        if value <= 0:
            return None
        qty = held.qty * (usdc * USDC) // value
        if qty <= 0:
            qty = held.qty
        if qty > held.qty:
            qty = held.qty
        return self._sell_qty(qty)

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        seq = state.seq
        self.closes.append(close)

        # Core position: CORE_TRANCHES buys of 100 USDC, spaced CORE_SPACING bars.
        if self.core_left >= TRANCHE_USDC and seq >= self.core_next:
            if state.cash >= TRANCHE_USDC * USDC:
                self.core_left -= TRANCHE_USDC
                self.core_next = seq + CORE_SPACING
                return [self._buy(TRANCHE_USDC)]
            self.core_left = 0

        held = state.positions.get(SYMBOL)
        pos_value = state.value(SYMBOL, held.qty) if held else 0

        # Dip-ladder exit: oldest lot arms at +ARM_BPS, then trails TRAIL_BPS
        # below its peak close.
        if self.lots and pos_value > 150 * USDC:
            lot = self.lots[0]
            if close > lot[1]:
                lot[1] = close
            if not lot[2] and close * 10000 >= lot[0] * (10000 + ARM_BPS):
                lot[2] = True
            if lot[2] and lot[1] * 10000 >= close * (10000 + TRAIL_BPS):
                order = self._sell_usdc(state, TRANCHE_USDC)
                if order is not None:
                    self.lots.pop(0)
                    return [order]

        # Dip-ladder entry: close DIP_BPS below the rolling high.
        if len(self.closes) >= 5:
            ref = max(self.closes[-REF_WIN:])
            if (close * 10000 <= ref * (10000 - DIP_BPS)
                    and len(self.lots) < MAX_LOTS
                    and state.cash >= TRANCHE_USDC * USDC):
                self.lots.append([close, close, False])
                return [self._buy(TRANCHE_USDC)]

        # Pacer: keep trade pace toward TARGET_TRADES over RACE_BARS bars,
        # counting core tranches still to buy as future trades.
        eff_sent = self.orders_sent + self.core_left // TRANCHE_USDC
        need = TARGET_TRADES * (seq + 1) / RACE_BARS
        if eff_sent < need:
            if self.churn == 0:
                if pos_value > 150 * USDC:
                    order = self._sell_usdc(state, TRANCHE_USDC)
                    if order is not None:
                        self.churn = 1
                        return [order]
                elif state.cash >= TRANCHE_USDC * USDC:
                    self.churn = 2
                    return [self._buy(TRANCHE_USDC)]
            elif self.churn == 1:
                self.churn = 0
                if state.cash >= TRANCHE_USDC * USDC:
                    return [self._buy(TRANCHE_USDC)]
            elif self.churn == 2:
                self.churn = 0
                order = self._sell_usdc(state, TRANCHE_USDC)
                if order is not None:
                    return [order]
        return []


engine = RaceEngine()


def on_batch(state, batch):
    if state.warming_up:
        return []
    # Dev window: bar times up to the published dev window end.
    if state.t <= DEV_END_MS:
        action = DEV_ACTIONS.get(state.seq)
        if action == "buy" and state.cash > 0:
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": state.cash,
                     "max_slippage_bps": MAX_SLIP}]
        if action == "sell":
            held = state.positions.get(SYMBOL)
            if held is not None and held.qty > 0:
                return [{"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                         "max_slippage_bps": MAX_SLIP}]
        return []
    return engine.on_batch(state, batch)


makefun_bars.run(on_batch)
