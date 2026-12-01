[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/zonzonbk88/btc-race-24h-20261201-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/zonzonbk88/btc-race-24h-20261201-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

# Grid + EMA-Band Scalp + Trend Rider — cbBTC 24h Bot

A long-only bot trading Coinbase Wrapped BTC (cbBTC) against USDC on
1-minute on-chain bars, built for make.fun's
`btc-race-24h-20261201-1800` ("Race a BTC trading bot live for 24
hours"). It starts with $1,000 paper USDC and races for the highest
net PnL on the 24 hours after the deadline.

## Strategy

Three books share one long-only position; every decision is integer
arithmetic on the bars' integer closes, so the bot is fully
deterministic.

- **Grid** — $100 lots, at most $600 held. Sticky price anchors: buy
  one lot when the close drops 22 bps below the last grid-buy anchor,
  sell one lot when it climbs 22 bps above the last grid-sell anchor.
  Anchors move only when a grid order goes out, so the book buys real
  pullbacks and sells real pops instead of churning on noise.
- **Scalp** — $100 lots, at most $400 held. Mean reversion around a
  40-bar EMA of closes: buy when the close sits 25 bps or more under
  the EMA, sell when it sits 25 bps or more over it. The wide band
  clears the ~15 bps a $100 lot pays per round trip in fee, slippage
  and pool impact.
- **Rider** — one $300 lot. Boards only a genuine uptrend: the close
  at least 55 bps above a 120-bar EMA that is itself rising over the
  last 60 bars. Exits on a close under the slow EMA or a 100 bps
  trailing stop off the peak since boarding. In a falling window the
  rider never boards.
- **Guard** — if equity falls 7% below its running peak, the bot
  flattens everything and sits out for 120 bars. No new buys are
  opened in the last 40 bars of the window.

## Local results (dev window, 1,440 one-minute bars)

Own exact-protocol replay: **net PnL +$21.65 on 56 trades, max
drawdown 0.71%, fees $2.89, 0 rejected orders**. The same parameters
also clear the previous 24-hour window (+$4.25 on 34 trades), which
ended nearly flat, so the bot is not tuned to one uptrend alone.
Official kit `grade-local` is the authority; see the build notes.

## How to run

```sh
python3 -P -s main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Standard library only. `vendor/makefun_bars.py` is a byte-identical
copy of the kit's Python SDK shim.

## License

MIT — see `LICENSE`.
