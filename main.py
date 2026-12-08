# BTC Ledger keeper: a drawdown-guarded trend bot for ETH, SOL and RAY quoted in BTC.
#
# The score is final BTC times one minus the worst drawdown of the equity curve
# (e_0 = 1 BTC, then holdings at each step's closes, then the final balance), so
# this bot is built from that arithmetic rather than from trading habit:
#   - BTC is the default home. A position opens only when a multi-hour trend is
#     confirmed strongly enough to clear the 0.3%-per-trade fee with room to
#     spare: fast EMA clear of slow EMA, 3h momentum past a per-asset bar, 8h
#     momentum positive, and the asset ranked among the strongest two.
#   - ETH enters at full size (its trend persists cleanest); SOL and RAY enter
#     as 20% probes that must earn their full weight with follow-through, so a
#     false breakout costs a fraction of the full position's bleed. Winners
#     then pyramid in small adds, each bought with open profit.
#   - Size is capped per asset and in total and scaled down when recent
#     volatility is high, because drawdown is marked on closes and multiplies
#     the result. While the equity curve sits in drawdown, the entry bar
#     rises, so the bot stops digging.
#   - Exits are layered and key off closes only (the widened high/low never
#     mark equity): a tight initial stop until a position proves itself, a
#     volatility-scaled trailing stop from the peak close, a hard stop, and a
#     portfolio drawdown brake that sheds the weakest position first, then
#     everything. There is deliberately no EMA-cross exit: in resampled
#     replay paths it whipsawed winners out on noise and cost more than it saved.
#   - One qualifying trade is guaranteed by a bounded-cost fallback late in the
#     window, since an entry with no filled trade takes no prize.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle line per 15-minute step
# and asset on stdin (ETH, SOL, RAY order), answered with exactly one JSON
# decision line on stdout, flushed before the next line is read. Prices are
# integer pBTC per unit. The bot mirrors the house ledger in exact integers
# (balances, quantities, pending fills at next opens, equity marked at step
# closes) so its sizing and its drawdown brake read the same numbers the
# scorer will. Signal math uses floats on ratios of those integers; every
# comparison is a pure function of the lines seen, so two runs agree exactly.
#
# Run by the grader as: python3 -P -s /bot/main.py  (standard library only).

import json
import sys

STEP_MS = 15 * 60_000
TOTAL_STEPS = 288
UNIVERSE = ("ETH", "SOL", "RAY")
START_PBTC = 10 ** 12
QTY_PER_UNIT = 10 ** 12

# Strategy parameters (chosen on walk-forward folds and resampled stress paths,
# never on the single practice path; see STRATEGY.md).
EMA_FAST = 6
EMA_SLOW = 24
EMA_BAND = 0.0015        # fast EMA must clear slow EMA by this much to enter
MOM_N = 12               # 3 hours of 15-minute candles
MOM_MIN = 0.012          # base 3h momentum needed to enter (fee round trip is 0.6%)
MOM_LONG_N = 32          # 8h momentum must also clear MOM_LONG_MIN
TRAIL_FLOOR = 0.032      # trailing stop: at least this give-back from peak close
TRAIL_VOL_MULT = 8.0     # ... or this many 15m volatilities, whichever is wider
TRAIL_CAP = 0.06
HARD_STOP = 0.035        # exit if close falls this far under the entry fill
COOLDOWN = 6             # steps to wait after an exit before re-entering an asset
CAP_TOTAL = 0.85         # most of equity ever exposed to alts at once
BASE_WEIGHT = {"ETH": 0.45, "SOL": 0.38, "RAY": 0.20}
VOL_TARGET = 0.0035      # 15m volatility the base weights are calibrated to
BRAKE_SOFT = 0.028       # equity drawdown that sheds the weakest position
BRAKE_HARD = 0.045       # equity drawdown that flattens everything
ENTRY_LAST_STEP = 278    # no fresh entries after this step (fills need a next open)
FALLBACK_STEP = 240      # guarantee one filled trade from here if none happened
FALLBACK_EXIT_GAIN = 0.010
FALLBACK_EXIT_STEP = 285

HOLD_LINE = '{"action":"hold"}'


def _value(qty, price):
    return (qty * price) // QTY_PER_UNIT


def _after_fee(x):
    return (x * 9970) // 10000


class AssetState:
    __slots__ = (
        "closes", "ema_fast", "ema_slow", "qty", "entry_price", "peak_close",
        "entry_step", "cooldown_until", "fallback", "pyramided", "last_add_price",
        "stage",
    )

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.qty = 0
        self.entry_price = 0
        self.peak_close = 0
        self.entry_step = -1
        self.cooldown_until = -1
        self.fallback = False
        self.pyramided = 0
        self.last_add_price = 0
        self.stage = 0


class Bot:
    """One bot instance per run. decide() maps one candle line to one decision line."""

    def __init__(self, params=None):
        p = dict(
            ema_fast=EMA_FAST, ema_slow=EMA_SLOW, ema_band=EMA_BAND,
            mom_n=MOM_N, mom_min=MOM_MIN, mom_long_n=MOM_LONG_N,
            trail_floor=TRAIL_FLOOR, trail_vol_mult=TRAIL_VOL_MULT, trail_cap=TRAIL_CAP,
            hard_stop=HARD_STOP, cooldown=COOLDOWN, cap_total=CAP_TOTAL,
            base_weight=dict(BASE_WEIGHT), vol_target=VOL_TARGET,
            brake_soft=BRAKE_SOFT, brake_hard=BRAKE_HARD,
            entry_last_step=ENTRY_LAST_STEP, fallback_step=FALLBACK_STEP,
            rank_top=2, use_brake=True, use_rank=True, vol_scale=True,
            mom_min_asset={"ETH": 0.009, "SOL": 0.012, "RAY": 0.035},
            ema_spread_min=0.0035,
            pyramid_gain=0.012, pyramid_add=0.20, use_pyramid=True,
            pyramid_levels=2,
            mom_long_min=0.006, dd_entry_mult=1.4, dd_entry_at=0.015,
            init_stop=0.022,
            staged=True, add_gain=0.005, probe_weight=0.20,
            staged_assets=["SOL", "RAY"],
        )
        if params:
            p.update(params)
        self.p = p
        self.assets = {a: AssetState() for a in UNIVERSE}
        self.btc = START_PBTC
        self.latest = {}
        self.pending = []  # [asset, side, amount, decided_step]
        self.t0 = None
        self.step = -1
        self.equity_peak = START_PBTC
        self.equity_now = START_PBTC
        self.dd_now = 0.0
        self.trades_filled = 0
        self._marked_step = -1

    # ----- ledger mirror -------------------------------------------------

    def _equity(self):
        e = self.btc
        for a in UNIVERSE:
            q = self.assets[a].qty
            if q > 0:
                e += _value(q, self.latest[a])
        return e

    def _resolve_pending(self, asset, step, open_price):
        """Apply or drop this asset's pending order now that its line arrived.

        An order decided last step fills at this open; an older one was
        rejected because the asset had no candle at the next step.
        """
        keep = []
        for pend in self.pending:
            a, side, amount, decided = pend
            if a != asset:
                keep.append(pend)
                continue
            if decided != step - 1:
                continue  # no candle at the fill step: rejected, nothing moved
            st = self.assets[asset]
            if side == "buy":
                q = (_after_fee(amount) * QTY_PER_UNIT) // open_price
                if q > 0:
                    self.btc -= amount
                    if st.qty == 0:
                        st.entry_price = open_price
                        st.peak_close = open_price
                        st.entry_step = step
                        st.stage = 1
                        st.last_add_price = open_price
                    else:
                        st.entry_price = (st.entry_price * st.qty + open_price * q) // (st.qty + q)
                    st.qty += q
                    self.trades_filled += 1
            else:
                gross = _value(amount, open_price)
                self.btc += _after_fee(gross)
                st.qty -= amount
                self.trades_filled += 1
                if st.qty <= 0:
                    st.qty = 0
                    st.fallback = False
                    st.pyramided = 0
                    st.stage = 0
                    st.last_add_price = 0
                    st.cooldown_until = step + self.p["cooldown"]
        self.pending = keep

    def _mark_equity(self, upto_step):
        """Mark equity for every completed step before upto_step (engine order:
        a step's equity is holdings at its closes after that step's fills)."""
        while self._marked_step < upto_step - 1:
            self._marked_step += 1
            e = self._equity()
            self.equity_now = e
            if e > self.equity_peak:
                self.equity_peak = e
            self.dd_now = (self.equity_peak - e) / self.equity_peak if self.equity_peak else 0.0

    def _pending_buy_spend(self):
        return sum(amount for (_, side, amount, _) in self.pending if side == "buy")

    def _has_pending(self, asset):
        return any(a == asset for (a, _, _, _) in self.pending)

    # ----- signals --------------------------------------------------------

    def _update_signals(self, st, close):
        st.closes.append(close)
        n = len(st.closes)
        kf = 2.0 / (self.p["ema_fast"] + 1)
        ks = 2.0 / (self.p["ema_slow"] + 1)
        if st.ema_fast is None:
            st.ema_fast = float(close)
            st.ema_slow = float(close)
        else:
            st.ema_fast += kf * (close - st.ema_fast)
            st.ema_slow += ks * (close - st.ema_slow)
        if st.qty > 0 and close > st.peak_close:
            st.peak_close = close
        return n

    def _momentum(self, st, n):
        if len(st.closes) <= n:
            return None
        return st.closes[-1] / st.closes[-1 - n] - 1.0

    def _volatility(self, st, n=16):
        xs = st.closes[-(n + 1):]
        if len(xs) < 5:
            return self.p["vol_target"]
        rs = [xs[i] / xs[i - 1] - 1.0 for i in range(1, len(xs))]
        m = sum(rs) / len(rs)
        var = sum((r - m) ** 2 for r in rs) / len(rs)
        return var ** 0.5

    def _rank_score(self, asset):
        st = self.assets[asset]
        mom = self._momentum(st, self.p["mom_n"])
        if mom is None:
            return None
        vol = self._volatility(st)
        return mom / max(vol, 0.001)

    def _exposure(self, e):
        total = 0.0
        weights = {}
        for a in UNIVERSE:
            q = self.assets[a].qty
            w = _value(q, self.latest[a]) / e if q > 0 and e > 0 else 0.0
            weights[a] = w
            total += w
        # Buys still waiting to fill are committed exposure.
        total += self._pending_buy_spend() / e if e > 0 else 0.0
        return total, weights

    # ----- decisions ------------------------------------------------------

    def _sell_line(self, asset, pct):
        pct = max(20, min(100, int(pct)))
        e = self._equity()
        st = self.assets[asset]
        want = (e * pct) // 100
        left = st.qty - sum(amt for (a, side, amt, _) in self.pending if side == "sell" and a == asset)
        if left <= 0:
            return HOLD_LINE
        q = (want * QTY_PER_UNIT) // self.latest[asset]
        if q == 0:
            return HOLD_LINE
        self.pending.append([asset, "sell", left if q >= left else q, self.step])
        return '{"action":"sell","pct":%d}' % pct

    def _buy_line(self, asset, target_weight, e):
        # pct of total holdings; keep a margin so the engine's own E (which
        # values just-filled positions exactly) can never reject for funds.
        available = self.btc - self._pending_buy_spend()
        if available <= 0 or e <= 0:
            return HOLD_LINE
        target_spend = target_weight * e
        if target_spend > 0.94 * available:
            target_spend = 0.94 * available
        pct = int(target_spend * 100.0 / e)
        if pct < 20:
            return HOLD_LINE
        pct = min(100, pct)
        spend = (e * pct) // 100
        if spend > available:
            return HOLD_LINE
        self.pending.append([asset, "buy", spend, self.step])
        return '{"action":"buy","pct":%d}' % pct

    def _exit_decision(self, asset, close):
        st = self.assets[asset]
        p = self.p
        if st.fallback:
            if close >= st.entry_price * (1.0 + FALLBACK_EXIT_GAIN) or self.step >= FALLBACK_EXIT_STEP:
                return self._sell_line(asset, 100)
            return HOLD_LINE
        vol = self._volatility(st)
        trail = min(p["trail_cap"], max(p["trail_floor"], p["trail_vol_mult"] * vol))
        if (p["init_stop"] is not None and st.entry_price > 0
                and st.peak_close <= st.entry_price * 1.01
                and close <= st.entry_price * (1.0 - p["init_stop"])):
            return self._sell_line(asset, 100)
        if st.peak_close > 0 and close <= st.peak_close * (1.0 - trail):
            return self._sell_line(asset, 100)
        if st.entry_price > 0 and close <= st.entry_price * (1.0 - p["hard_stop"]):
            return self._sell_line(asset, 100)
        if p["use_brake"]:
            if self.dd_now >= p["brake_hard"]:
                return self._sell_line(asset, 100)
            if self.dd_now >= p["brake_soft"]:
                held = [a for a in UNIVERSE if self.assets[a].qty > 0]
                weakest = min(held, key=lambda a: (self._rank_score(a) is None, self._rank_score(a) or 0.0))
                if asset == weakest:
                    return self._sell_line(asset, 100)
        return HOLD_LINE

    def _entry_decision(self, asset, close, n_closes):
        st = self.assets[asset]
        p = self.p
        if self.step > p["entry_last_step"] or self.step >= TOTAL_STEPS - 1:
            return HOLD_LINE
        if n_closes < p["ema_slow"] - 8:
            return HOLD_LINE
        if self.step < st.cooldown_until:
            return HOLD_LINE
        if p["use_brake"] and self.dd_now >= p["brake_soft"]:
            return HOLD_LINE
        if st.ema_fast is None or st.ema_fast <= st.ema_slow * (1.0 + p["ema_band"]):
            return HOLD_LINE
        if st.ema_fast / st.ema_slow - 1.0 < p["ema_spread_min"]:
            return HOLD_LINE
        if close <= st.ema_slow:
            return HOLD_LINE
        mom = self._momentum(st, p["mom_n"])
        mom_long = self._momentum(st, p["mom_long_n"])
        mom_min = p["mom_min"]
        if p["mom_min_asset"] and asset in p["mom_min_asset"]:
            mom_min = p["mom_min_asset"][asset]
        if self.dd_now >= p["dd_entry_at"]:
            mom_min *= p["dd_entry_mult"]
        if mom is None or mom < mom_min:
            return HOLD_LINE
        if mom_long is None or mom_long <= p["mom_long_min"]:
            return HOLD_LINE
        if p["use_rank"]:
            scores = {a: self._rank_score(a) for a in UNIVERSE}
            ranked = sorted((a for a in UNIVERSE if scores[a] is not None),
                            key=lambda a: scores[a], reverse=True)
            if asset not in ranked[: p["rank_top"]]:
                return HOLD_LINE
        e = self._equity()
        total, _ = self._exposure(e)
        weight = p["base_weight"][asset]
        if p["vol_scale"]:
            vol = self._volatility(st)
            scale = p["vol_target"] / max(vol, 0.001)
            scale = max(0.55, min(1.15, scale))
            weight *= scale
        if p["staged"] and (p["staged_assets"] is None or asset in p["staged_assets"]):
            # Probe first: a small entry that must earn its full size with
            # follow-through, so a false breakout costs a fraction of the
            # full position's bleed instead of all of it.
            if total + p["probe_weight"] > p["cap_total"] or weight < 0.20:
                return HOLD_LINE
            return self._buy_line(asset, p["probe_weight"], e)
        if total + weight > p["cap_total"]:
            weight = p["cap_total"] - total
        if weight < 0.20:
            return HOLD_LINE
        return self._buy_line(asset, weight, e)

    def _target_weight(self, asset):
        p = self.p
        weight = p["base_weight"][asset]
        if p["vol_scale"]:
            vol = self._volatility(self.assets[asset])
            scale = max(0.55, min(1.15, p["vol_target"] / max(vol, 0.001)))
            weight *= scale
        return weight

    def _pyramid_decision(self, asset, close):
        """Grow a winning position in stages, each add bought with open profit.

        Stage 1 is the 20% probe. Stage 2 tops up to the asset's target
        weight once the probe is up add_gain with the trend intact. Stage 3
        is one further pyramid add on continued strength. Without staged
        entry this is the plain pyramid: adds on pyramid_gain steps.
        """
        st = self.assets[asset]
        p = self.p
        if not p["use_pyramid"] or st.fallback:
            return HOLD_LINE
        if self.step > p["entry_last_step"] - 16:
            return HOLD_LINE
        if st.ema_fast is None or st.ema_fast <= st.ema_slow * (1.0 + p["ema_band"]):
            return HOLD_LINE
        mom = self._momentum(st, p["mom_n"])
        mom_min = p["mom_min"]
        if p["mom_min_asset"] and asset in p["mom_min_asset"]:
            mom_min = p["mom_min_asset"][asset]
        if mom is None or mom < mom_min * 0.7:
            return HOLD_LINE
        e = self._equity()
        total, weights = self._exposure(e)
        if p["staged"] and st.stage == 1 and (p["staged_assets"] is None or asset in p["staged_assets"]):
            if st.entry_price <= 0 or close < st.entry_price * (1.0 + p["add_gain"]):
                return HOLD_LINE
            add = self._target_weight(asset) - weights[asset]
            if total + add > p["cap_total"]:
                add = p["cap_total"] - total
            if add < 0.20:
                return HOLD_LINE
            line = self._buy_line(asset, add, e)
            if line != HOLD_LINE:
                st.stage = 2
                st.last_add_price = close
            return line
        if st.pyramided >= p["pyramid_levels"]:
            return HOLD_LINE
        ref = st.last_add_price if st.last_add_price > 0 else st.entry_price
        if ref <= 0 or close < ref * (1.0 + p["pyramid_gain"]):
            return HOLD_LINE
        add = p["pyramid_add"]
        if total + add > p["cap_total"]:
            add = p["cap_total"] - total
        if add < 0.20:
            return HOLD_LINE
        line = self._buy_line(asset, add, e)
        if line != HOLD_LINE:
            st.pyramided += 1
            st.last_add_price = close
        return line

    def _fallback_decision(self, asset):
        p = self.p
        if self.trades_filled > 0 or self._pending_buy_spend() > 0:
            return HOLD_LINE
        if self.step < p["fallback_step"] or self.step > TOTAL_STEPS - 3:
            return HOLD_LINE
        scores = {a: self._rank_score(a) for a in UNIVERSE}
        ranked = sorted((a for a in UNIVERSE if scores[a] is not None),
                        key=lambda a: scores[a], reverse=True)
        if not ranked:
            return HOLD_LINE
        if asset != ranked[0] and self.step < p["fallback_step"] + 20:
            return HOLD_LINE
        self.assets[asset].fallback = True
        return self._buy_line(asset, 0.20, self._equity())

    def decide(self, asset, t, open_, high, low, close):
        if self.t0 is None:
            self.t0 = t
        step = (t - self.t0) // STEP_MS
        if step > self.step:
            self._mark_equity(step)
            self.step = step
        self._resolve_pending(asset, step, open_)
        self.latest[asset] = close
        st = self.assets[asset]
        n_closes = self._update_signals(st, close)
        if step >= TOTAL_STEPS - 1:
            return HOLD_LINE
        if self._has_pending(asset):
            return HOLD_LINE
        if st.qty > 0:
            line = self._exit_decision(asset, close)
            if line != HOLD_LINE:
                return line
            return self._pyramid_decision(asset, close)
        line = self._entry_decision(asset, close, n_closes)
        if line != HOLD_LINE:
            return line
        return self._fallback_decision(asset)


def _parse_line(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    if asset not in UNIVERSE or type(t) is not int:
        return None
    vals = []
    for key in ("open", "high", "low", "close"):
        v = c.get(key)
        if not (isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 20):
            return None
        vals.append(int(v))
    if vals[0] <= 0 or vals[3] <= 0:
        return None
    return asset, t, vals[0], vals[1], vals[2], vals[3]


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        parsed = _parse_line(line)
        if parsed is None:
            out.write(HOLD_LINE + "\n")
        else:
            out.write(bot.decide(*parsed) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
