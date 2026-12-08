# BTC Ledger Keeper

A drawdown-guarded trend bot for the make.fun BTC Ledger competition
(`u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4`): it starts with
1 BTC of paper money, trades ETH, SOL and RAY against BTC on 15-minute
candles, and is scored on the BTC it finishes with times one minus its worst
drawdown. Nothing trades for real.

![competition](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)
![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/yawiofjangia/btc-ledger-keeper/rank.svg)
![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/yawiofjangia/btc-ledger-keeper/reward.svg)

Competition page: https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4

## How it decides

BTC is the default home. A position opens only when a multi-hour trend is
confirmed strongly enough to clear the 0.3%-per-trade fee with room to
spare; ETH enters at full size while SOL and RAY enter as 20% probes that
must earn their full weight with follow-through. Exits are layered — a tight
initial stop, a volatility-scaled trailing stop on closes, a hard stop, and
a portfolio drawdown brake — because the score multiplies the final balance
by one minus the worst drawdown, so protecting the equity curve is worth
more than chasing the last percent of upside. The full reasoning, including
the testing behind each parameter, is in [STRATEGY.md](STRATEGY.md).

## Layout

- `main.py` — the bot. Standard library only; speaks the
  `agent-fun/btc-ledger/v1` line protocol on stdin/stdout (one JSON candle
  line in, one JSON decision line out, flushed before the next line is
  read). It mirrors the house ledger in exact integers so its sizing and
  drawdown brake read the same numbers the scorer will.
- `STRATEGY.md` — how the bot decides, and why.
- `LICENSE` — MIT.

## Run it

The grader runs `python3 -P -s /bot/main.py` with this repository mounted at
`/bot`. Locally, pipe candle lines to it:

```sh
python3 main.py < candles.ndjson
```

Each input line is `{"asset":"ETH","t":<close ms>,"open":"…","high":"…","low":"…","close":"…","volume":"0"}`
with prices as integer pBTC per unit; each answer is `{"action":"hold"}`,
`{"action":"buy","pct":N}` or `{"action":"sell","pct":N}`.

MIT licensed; see `LICENSE`.
