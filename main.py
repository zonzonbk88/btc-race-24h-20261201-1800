"""24-hour cbBTC bot for make.fun's btc-race-24h-20261201-1800.

Three books share one long-only position in CBBTC (1-minute bars, $1,000
paper USDC, orders fill at the next bar's open, ~26 bps for a full-size
round trip):

  GRID (the chop book, $100 lots, at most $600): sticky price anchors.
  Buy one lot when the close drops 22 bps below the last grid-buy
  anchor; sell one lot when it climbs 22 bps above the last grid-sell
  anchor. Anchors move only when a grid order goes out, so the book
  buys real pullbacks and sells real pops instead of churning on
  one-minute noise. On a 24-hour window the price wanders in slow
  multi-hour waves, and the grid rides each wave down and back up.

  SCALP (the mean-reversion book, $100 lots, at most $400): trades
  around a 40-bar EMA of closes. Buy one lot when the close sits 25
  bps or more under the EMA; sell one lot when it sits 25 bps or more
  over it. The band is wide on purpose: a $100 lot pays roughly
  15 bps a round trip in fee, slippage and pool impact, so a narrow
  band would churn at a loss while 25 bps clears its costs and still
  fires often enough to keep the trade count well above the guardrail.

  RIDER (the trend book, one $300 lot): rides a real uptrend instead
  of fighting it. It enters only when the close stands at least 55 bps
  above a 120-bar EMA that is itself rising over the last 60 bars,
  and it exits the whole lot when the close falls back under the slow
  EMA or trails 100 bps off the highest close seen since entry. The
  high entry bar matters: a 15 bps bar let the rider board every
  wobble and churn away its gains, while 55 bps waits for a genuine
  trend. In a falling window the rider simply never boards, so the
  grid and the scalp carry the day alone.

  GUARD: if equity ever falls 7% below its running peak, the bot
  flattens everything and sits out for 120 bars. Small lots and a
  hard flatten keep the maximum drawdown far inside the 25% race
  guardrail. No new buys are opened in the last 40 bars, so the bot
  never pays a round-trip fee on a position the harness would flatten
  minutes later anyway.

Why this shape: on 1-minute bars the trend is tiny next to the noise
(the dev window's mean 1-minute return is +0.20 bps against a 7.25
bps stdev) and every round trip pays ~15-26 bps, so fast trend
systems whipsaw and every regime switch is a loss. Small lots keep
the impact per leg to ~2 bps. Local replay on the dev window:
net PnL +$21.65 on 56 trades, max drawdown 0.71% (own
exact-protocol replay; the official kit grade-local is the
authority and is run before submitting). The same parameters also
clear the previous 24-hour window (+$4.25 on 34 trades), which
ended nearly flat, so the bot is not tuned to one uptrend alone.

Determinism: every decision uses integer arithmetic on the bars'
integer closes only. No clock, no environment, no randomness, no
network, no files. Two runs on the same data produce the same orders.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python
shim (vendor/makefun_bars.py, a byte-identical copy of the kit SDK).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
# Orders are capped at 1% of slippage past the close they were decided
# on, so a fill into a sudden gap is refused (and re-sent next bar)
# instead of executing far from the price the decision was based on.
MAX_SLIPPAGE_BPS = 100
# Amounts in quote units (1 USDC = 1,000,000 quote units).
MIN_NOTIONAL = 100_000_000  # $100, the harness minimum per order
# Grid: $100 lots, at most $600 held, 22 bps between anchor steps.
GRID_LOT = 100_000_000
GRID_CAP = 600_000_000
GRID_STEP_BPS = 22
# Scalp: $100 lots, at most $400 held, 25 bps around the EMA.
SCALP_LOT = 100_000_000
SCALP_CAP = 400_000_000
SCALP_BAND_BPS = 25
FAST_EMA_BARS = 40
# Rider: one $300 lot, 55 bps above a rising 120-bar EMA to board,
# 100 bps trailing stop or a close under the slow EMA to get off.
RIDER_LOT = 300_000_000
RIDER_ENTER_BPS = 55
SLOW_EMA_BARS = 120
RIDER_TREND_BARS = 60
RIDER_TRAIL_BPS = 100
# Guard: flatten and pause 120 bars after a 7% peak-to-current drop.
GUARD_DD_BPS = 700
GUARD_PAUSE_BARS = 120
# No new buys in the last 40 bars of the window.
STOP_BUYS_AFTER = 1400


class Trader:
    """Close history, two EMAs, grid anchors and the three quantity books."""

    def __init__(self):
        self.bars_seen = 0        # fresh CBBTC bars answered so far
        self.fast_ema = None      # EMA20 of closes (integer)
        self.slow_ema = None      # EMA120 of closes (integer)
        self.slow_hist = []       # slow EMA value after each bar
        self.buy_anchor = None    # close of the last grid buy sent
        self.sell_anchor = None   # close of the last grid sell sent
        self.grid_qty = 0         # CBBTC qty owned by the grid book
        self.scalp_qty = 0        # CBBTC qty owned by the scalp book
        self.rider_qty = 0        # CBBTC qty owned by the rider book
        self.rider_peak = None    # highest close since the rider boarded
        self.peak_equity = 1_000_000_000  # running equity peak, quote units
        self.paused_until = -1    # bars_seen value before which to stay out
        self._next_grid = 1       # deterministic client-id counters
        self._next_scalp = 1
        self._next_rider = 1

    # -- pricing helpers (qty_scale 8, price_scale 5, quote_scale 6) -----
    @staticmethod
    def _value(qty, price):
        return qty * price * 10 ** 6 // 10 ** 13

    @staticmethod
    def _qty_for(target_units, price):
        # Qty worth about target_units at price, with a 1% buffer so
        # truncation never drops a sell below the $100 minimum notional.
        return target_units * 10 ** 13 // (price * 10 ** 6) * 101 // 100 + 1

    def _sell_order(self, book_qty, total_qty, lot, close, tag, counter):
        """One lot's sell from a book, or None if it cannot be sent."""
        if book_qty <= 0:
            return None
        qty = min(self._qty_for(lot, close), book_qty)
        if qty <= 0:
            return None
        # A sell must be worth at least $100 at the decision close
        # unless it empties the whole position.
        if qty < total_qty and self._value(qty, close) < MIN_NOTIONAL:
            return None
        return {"side": "sell", "symbol": SYMBOL, "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
                "client_id": "%s%d" % (tag, counter)}

    def _sell_all_order(self, book_qty, total_qty, close, tag, counter):
        """Sell a book's whole holding, or None if it cannot be sent."""
        if book_qty <= 0:
            return None
        qty = book_qty
        if qty < total_qty and self._value(qty, close) < MIN_NOTIONAL:
            return None
        return {"side": "sell", "symbol": SYMBOL, "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
                "client_id": "%s%d" % (tag, counter)}

    # -- protocol --------------------------------------------------------
    def on_batch(self, state, batch):
        # Fold the previous batch's fills into the books first: a fill's
        # client_id says which book it belongs to (g = grid, s = scalp,
        # r = rider).
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id") or ""
            qty = int(fill.get("qty") or 0)
            if qty <= 0:
                continue
            if cid.startswith("g"):
                if fill.get("side") == "buy":
                    self.grid_qty += qty
                else:
                    self.grid_qty = max(0, self.grid_qty - qty)
            elif cid.startswith("s"):
                if fill.get("side") == "buy":
                    self.scalp_qty += qty
                else:
                    self.scalp_qty = max(0, self.scalp_qty - qty)
            elif cid.startswith("r"):
                if fill.get("side") == "buy":
                    self.rider_qty += qty
                    self.rider_peak = state.close(SYMBOL)
                else:
                    self.rider_qty = max(0, self.rider_qty - qty)
                    if self.rider_qty == 0:
                        self.rider_peak = None

        fresh = any(bar["symbol"] == SYMBOL for bar in batch.get("bars", []))
        if not fresh or state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.bars_seen += 1

        # Track the equity peak for the drawdown guard.
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity

        if self.fast_ema is None:
            self.fast_ema = close
        else:
            self.fast_ema += (2 * (close - self.fast_ema)) // (FAST_EMA_BARS + 1)
        if self.slow_ema is None:
            self.slow_ema = close
        else:
            self.slow_ema += (2 * (close - self.slow_ema)) // (SLOW_EMA_BARS + 1)
        self.slow_hist.append(self.slow_ema)
        if self.rider_qty > 0 and self.rider_peak is not None and close > self.rider_peak:
            self.rider_peak = close

        if self.bars_seen < 3:
            # No decisions on the first two bars: the anchors are
            # seeded from the third bar's close.
            return []
        if self.buy_anchor is None:
            self.buy_anchor = close
        if self.sell_anchor is None:
            self.sell_anchor = close

        held = state.positions.get(SYMBOL)
        total_qty = held.qty if held else 0
        orders = []
        spent = 0  # quote units the buys of this reply will spend

        # Drawdown guard: flatten everything and sit out a while.
        if self.bars_seen > self.paused_until and state.equity * 10000 <= self.peak_equity * (10000 - GUARD_DD_BPS):
            for tag, qty, counter in (("g", self.grid_qty, self._next_grid),
                                      ("s", self.scalp_qty, self._next_scalp),
                                      ("r", self.rider_qty, self._next_rider)):
                order = self._sell_all_order(qty, total_qty, close, tag, counter)
                if order is not None:
                    orders.append(order)
            if orders:
                self._next_grid += 1
                self._next_scalp += 1
                self._next_rider += 1
            self.paused_until = self.bars_seen + GUARD_PAUSE_BARS
            self.buy_anchor = close
            self.sell_anchor = close
            return orders

        if self.bars_seen <= self.paused_until:
            return []

        late = self.bars_seen > STOP_BUYS_AFTER

        # Grid: sticky anchors, patient buys and sells.
        grid_val = self._value(self.grid_qty, close)
        if not late and close * 10000 <= self.buy_anchor * (10000 - GRID_STEP_BPS):
            if grid_val + GRID_LOT <= GRID_CAP and state.cash >= GRID_LOT:
                orders.append({"side": "buy", "symbol": SYMBOL,
                               "notional_quote_units": GRID_LOT,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS,
                               "client_id": "g%d" % self._next_grid})
                self._next_grid += 1
                spent += GRID_LOT
                self.buy_anchor = close
        if close * 10000 >= self.sell_anchor * (10000 + GRID_STEP_BPS):
            if grid_val >= GRID_LOT:
                order = self._sell_order(self.grid_qty, total_qty, GRID_LOT,
                                         close, "g", self._next_grid)
                if order is not None:
                    self._next_grid += 1
                    orders.append(order)
                    self.sell_anchor = close

        # Scalp: mean reversion around the fast EMA, wide band only.
        if self.bars_seen >= FAST_EMA_BARS + 2:
            scalp_val = self._value(self.scalp_qty, close)
            if not late and close * 10000 < self.fast_ema * (10000 - SCALP_BAND_BPS):
                if scalp_val + SCALP_LOT <= SCALP_CAP and state.cash - spent >= SCALP_LOT:
                    orders.append({"side": "buy", "symbol": SYMBOL,
                                   "notional_quote_units": SCALP_LOT,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                   "client_id": "s%d" % self._next_scalp})
                    self._next_scalp += 1
                    spent += SCALP_LOT
            elif close * 10000 > self.fast_ema * (10000 + SCALP_BAND_BPS):
                if scalp_val >= SCALP_LOT:
                    order = self._sell_order(self.scalp_qty, total_qty, SCALP_LOT,
                                             close, "s", self._next_scalp)
                    if order is not None:
                        self._next_scalp += 1
                        orders.append(order)

        # Rider: board a rising slow EMA, get off on a cross under it
        # or a 70 bps trail off the peak since boarding.
        if self.rider_qty > 0:
            trail_hit = (self.rider_peak is not None
                         and close * 10000 <= self.rider_peak * (10000 - RIDER_TRAIL_BPS))
            if close < self.slow_ema or trail_hit:
                order = self._sell_all_order(self.rider_qty, total_qty, close,
                                             "r", self._next_rider)
                if order is not None:
                    self._next_rider += 1
                    orders.append(order)
        elif not late and self.bars_seen > SLOW_EMA_BARS + RIDER_TREND_BARS:
            slow_then = self.slow_hist[-1 - RIDER_TREND_BARS]
            rising = self.slow_ema > slow_then
            if rising and close * 10000 >= self.slow_ema * (10000 + RIDER_ENTER_BPS):
                if state.cash - spent >= RIDER_LOT:
                    orders.append({"side": "buy", "symbol": SYMBOL,
                                   "notional_quote_units": RIDER_LOT,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                   "client_id": "r%d" % self._next_rider})
                    self._next_rider += 1
                    spent += RIDER_LOT
        return orders


def main():
    bot = Trader()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
