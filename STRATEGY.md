# Strategy — BTC Ledger keeper

## What the score rewards

The score is `floor(F × e_w / peak_w)` pBTC: the final BTC balance times one
minus the worst drawdown of the equity curve (`e_0 = 1` BTC, then total
holdings at each step's closes, then `F`). Two consequences drive every
choice below:

1. Drawdown multiplies the result, so giving back gains is taxed twice —
   once in `F`, once in `(1 − D)`. A +20% finish with a 15% drawdown scores
   1.02; a +8% finish with a 3% drawdown scores 1.0476. Protecting the curve
   early matters most, because `e_0` is the first peak: any early loss is
   drawdown from the start.
2. Every filled trade pays 0.3%, so a round trip costs ≈0.6% of the traded
   amount before any price move, and the minimum trade is 20% of holdings.
   Churn is the fastest way to bleed the ledger (the kit's one-candle
   momentum baseline makes 440 trades on the practice window and finishes at
   0.62). Entries therefore need an expected move comfortably above the fee,
   and exits need hysteresis so noise cannot shake the bot in and out.

The final window (2026-12-11T12:15Z to 2026-12-14T12:00Z) is recorded after
entries close, so nothing here is fitted to the practice path. Parameters
were chosen on walk-forward folds of the practice window and on resampled
stress paths (joint block bootstrap of the three assets' returns, so
cross-asset correlation survives), then checked for a flat parameter
neighbourhood — every ±25% perturbation of the key thresholds moves the
stress median by less than half a percent.

## The bot in one paragraph

BTC is the default home. The bot mirrors the house ledger in exact integers
(BTC balance, quantities, pending fills at next opens, equity marked at step
closes), so its sizing and its drawdown brake read the same numbers the
scorer will. A position opens only when a multi-hour trend is confirmed: the
6-candle EMA clear of the 24-candle EMA by at least 0.35%, price above the
slow EMA, 3-hour momentum past a per-asset bar (ETH 0.9%, SOL 1.2%, RAY
3.5%), 8-hour momentum above +0.6%, and the asset ranked in the top two by
momentum per unit volatility. ETH — whose 4-hour momentum persists best in
the practice data — enters at full size; SOL and RAY enter as 20% probes
that must gain 0.5% with the trend intact before topping up to target
weight, so a false breakout costs a fraction of the full position's bleed.
Winners pyramid in up to two further 20% adds, each bought with open profit.
Target weights are ETH 45%, SOL 38%, RAY 20% of equity, scaled down when
15-minute volatility runs hot, with total alt exposure capped at 85%. While
the equity curve sits more than 1.5% under its peak, the entry bar rises
40%, so the bot stops digging.

## Exits

All exits key off closes, because equity is marked on closes and the
widened high/low never mark anything:

- **Initial stop** — until a position's peak close is 1% above its entry
  fill, a close 2.2% under the fill exits. False entries are cut while they
  are still small.
- **Trailing stop** — a close below the position's peak close by
  `max(3.2%, 8 × 15m volatility)` (capped at 6%) exits. This is the main
  trend-riding exit: wide enough to survive ordinary pullbacks, tight
  enough to keep most of a move.
- **Hard stop** — a close 3.5% under the entry fill exits regardless.
- **Drawdown brake** — at 2.8% equity drawdown the weakest held position
  (lowest momentum-per-volatility) is sold; at 4.5% everything is sold and
  entries pause while the brake is active. The brake cannot undo drawdown
  already recorded; it stops it deepening, which is where the score leaks.
- **Cooldown** — 6 steps (1.5h) after an exit before the same asset can
  re-enter, and re-entry needs the full confirmation set again.

There is deliberately no EMA-cross exit. In resampled replay paths it
whipsawed winning positions out on noise, paid the fee both ways, and
missed the continuation — removing it lifted the stress median score from
1.000 to 1.018 with no other change. The trailing stop already exits
genuine trend breaks, one close later and far more selectively.

## End of window and the one-trade bar

No fresh entries after step 278 (a fill needs a next open, and a late entry
has no time to earn back its 0.6% round trip); exits stay live through step
286. Holding into the close is free of extra cost — the end-of-window sale
charges the same 0.3% as any sell. If no trade has filled by step 240, the
bot buys 20% of the strongest asset as eligibility insurance (an entry with
no filled trade takes no prize), exiting at +1% or step 285; worst-case
cost is a few tenths of a percent of equity.

## What the testing showed

Practice window (288 steps, graded exactly as the server grades it):
score 1.0307 BTC-equivalent, final 1.0462 BTC, worst drawdown 1.49%, 3
filled trades, 0.0046 BTC of fees, no rejected orders. The bot sat out the
flat first two days entirely and entered ETH and SOL as the late rally
confirmed. On 200 block-bootstrapped stress paths the median score is
1.027 (72% beat holding BTC, worst path 0.947, worst drawdown 3.2%); on a
second seed with longer blocks the median is 1.021. In synthetic regimes it
keeps ≈0.96 of score through a −10% downtrend where buy-and-hold ETH keeps
0.82, and captures about half of buy-and-hold's upside in a steady rally
with a third of its drawdown — the trade the scoring formula asks for.

## Determinism

No randomness, no wall-clock, no network, fixed asset order (ETH, SOL, RAY).
Signal math is float ratios of the integer prices; every comparison is a
pure function of the lines seen, so the two grader executions produce
identical action logs. Malformed input lines are answered with a clean
`{"action":"hold"}` so the bot never leaves lockstep.
