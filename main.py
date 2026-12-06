"""BTC Ledger entry: breakout trend bot for ETH/SOL/RAY quoted in BTC.

Per asset, independent state. Entry on a 36-candle (9h) breakout confirmed by a
rising 24-candle SMA; exits only via a 2.5% hard stop from the fill price or a
6% trailing stop from the position's peak close, plus a portfolio drawdown guard
that liquidates everything at a 3% equity drawdown and pauses new buys for 24
steps. All math is exact Python integers; no randomness, no wall clock, no I/O
besides stdin/stdout, so two runs give identical decisions on every line.
See STRATEGY.md for the full description."""
import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
QTY = 10 ** 12
HOLD = {"action": "hold"}

DEFAULTS = {
    "fast_n": 4,          # fast SMA length (candles)
    "slow_n": 16,         # slow SMA length (candles)
    "entry_bps": 50,      # buy when close > slow_sma * (1 + entry_bps/1e4) and fast > slow
    "exit_bps": 50,       # sell when close < slow_sma * (1 - exit_bps/1e4)
    "stop_bps": 250,      # sell when close <= entry_fill_open * (1 - stop_bps/1e4)
    "trail_bps": 0,       # 0 = off; sell when close <= peak_close * (1 - trail_bps/1e4)
    "buy_pct": 30,        # % of total holdings per buy
    "dd_guard_bps": 300,  # 0 = off; sell-all + cooldown when E < peak*(1-dd/1e4)
    "cooldown_steps": 24, # no new buys for this many steps after a guard trigger
    "min_hold_steps": 0,  # do not sell within this many steps of a buy fill
    "no_buy_last_steps": 0,
    "total_steps": 288,
    "exit_mode": "cross",   # "cross": exit on SMA crossover/threshold; "trail_only": exit only via stop/trailing stop
    "entry_mode": "sma",    # "sma": fast>slow + close above slow by entry_bps; "breakout": close above max close of prior breakout_n candles
    "breakout_n": 24,
    "trend_filter_n": 0,    # 0 = off; buy only when slow SMA now > slow SMA this many candles ago
    "reentry_block_steps": 0,  # 0 = off; after a stop/trailing exit, no new buy of that asset for this many steps
    "pyramid_pct": 0,       # 0 = off; one extra buy of this % of E when price rises pyramid_bps above entry
    "pyramid_bps": 300,
}
PARAMS = {
    "fast_n": 6,
    "slow_n": 24,
    "entry_bps": 120,
    "exit_bps": 50,
    "stop_bps": 250,
    "trail_bps": 600,
    "buy_pct": 33,
    "dd_guard_bps": 300,
    "cooldown_steps": 24,
    "min_hold_steps": 0,
    "no_buy_last_steps": 0,
    "total_steps": 288,
    "exit_mode": "trail_only",
    "entry_mode": "breakout",
    "breakout_n": 36,
    "trend_filter_n": 24,
    "reentry_block_steps": 0,
    "pyramid_pct": 0,
    "pyramid_bps": 300,
}


def _sma(closes, n):
    if len(closes) < n:
        return None
    return sum(closes[-n:]) // n


class Bot:
    def __init__(self, params=None):
        p = dict(DEFAULTS)
        if params:
            p.update(params)
        self.p = p
        self.balance = 10 ** 12
        self.qty = {}
        self.latest = {}
        self.closes = {}
        self.pending = {}   # asset -> (side, amount, t)  buy: spend pBTC; sell: qty
        self.entry_open = {}
        self.peak_close = {}
        self.fill_step = {}
        self.step = -1
        self.last_t = None
        self.peak_e = 10 ** 12
        self.cooldown_until = -1
        self.blocked_until = {}  # asset -> step before which no new buy of it
        self.pyramid_done = set()

    # -- ledger replica -------------------------------------------------
    def _settle(self, asset, t, open_):
        pend = self.pending.pop(asset, None)
        if pend is None:
            return
        side, amount, pt = pend[0], pend[1], pend[2]
        is_pyramid = len(pend) > 3 and pend[3]
        if t != pt + STEP_MS:
            return  # rejected (no_candle): nothing changes
        if side == "buy":
            q = ((amount * 9970 // 10000) * QTY) // open_
            if q == 0:
                return
            self.balance -= amount
            self.qty[asset] = self.qty.get(asset, 0) + q
            if not is_pyramid:
                self.entry_open[asset] = open_
                self.peak_close[asset] = open_
                self.fill_step[asset] = self.step
        else:
            gross = (amount * open_) // QTY
            self.balance += gross * 9970 // 10000
            self.qty[asset] = self.qty.get(asset, 0) - amount
            if self.qty[asset] <= 0:
                self.qty[asset] = 0
                self.entry_open.pop(asset, None)
                self.peak_close.pop(asset, None)

    def _equity(self):
        e = self.balance
        for a, q in self.qty.items():
            if q > 0:
                e += (q * self.latest[a]) // QTY
        return e

    # -- decision -------------------------------------------------------
    def decide(self, line):
        try:
            c = line if isinstance(line, dict) else json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isdigit() and isinstance(close, str) and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)
        if self.last_t is None or t != self.last_t:
            self.step += 1
            self.last_t = t
        self._settle(asset, t, o)
        self.latest[asset] = k
        self.closes.setdefault(asset, []).append(k)
        held = self.qty.get(asset, 0) > 0
        if held and k > self.peak_close.get(asset, 0):
            self.peak_close[asset] = k

        p = self.p
        e = self._equity()
        if e > self.peak_e:
            self.peak_e = e

        # Drawdown guard: sell everything, reset peak, block buys for a while.
        guard = p["dd_guard_bps"] > 0 and e * 10000 < self.peak_e * (10000 - p["dd_guard_bps"])
        if guard:
            self.peak_e = e
            self.cooldown_until = self.step + p["cooldown_steps"]
            if held and asset not in self.pending:
                return self._sell(asset, e, 100)
            return HOLD
        if self.step < self.cooldown_until:
            # Cooling down: no new buys, but trend exits still apply.
            if held and asset not in self.pending:
                return self._maybe_exit(asset, k, e)
            return HOLD

        if asset in self.pending:
            return HOLD
        if held:
            exit_decision = self._maybe_exit(asset, k, e)
            if exit_decision is not HOLD:
                return exit_decision
            # Pyramid: add once when the position is comfortably in profit and the trend still holds.
            if p["pyramid_pct"] > 0 and asset not in self.pyramid_done:
                entry = self.entry_open.get(asset)
                if entry is not None and k * 10000 >= entry * (10000 + p["pyramid_bps"]):
                    if self.step < self.cooldown_until:
                        return HOLD
                    spend = (e * p["pyramid_pct"]) // 100
                    waiting = sum(v[1] for v in self.pending.values() if v[0] == "buy")
                    if spend > self.balance - waiting or spend <= 0:
                        return HOLD
                    self.pending[asset] = ("buy", spend, t, True)
                    self.pyramid_done.add(asset)
                    return {"action": "buy", "pct": p["pyramid_pct"]}
            return HOLD
        # Not holding: consider a buy.
        if self.step < self.blocked_until.get(asset, -1):
            return HOLD
        if self.step >= p["total_steps"] - p["no_buy_last_steps"]:
            return HOLD
        closes = self.closes[asset]
        if p["trend_filter_n"] > 0:
            n = p["trend_filter_n"]
            if len(closes) < p["slow_n"] + n:
                return HOLD
            slow_now = _sma(closes, p["slow_n"])
            slow_then = sum(closes[-p["slow_n"] - n:-n]) // p["slow_n"]
            if slow_now is None or slow_now <= slow_then:
                return HOLD
        if p["entry_mode"] == "breakout":
            if len(closes) < p["breakout_n"] + 1:
                return HOLD
            prev_max = max(closes[-p["breakout_n"] - 1:-1])
            if k <= prev_max:
                return HOLD
        else:
            if len(closes) < p["slow_n"]:
                return HOLD
            fast = _sma(closes, p["fast_n"])
            slow = _sma(closes, p["slow_n"])
            if fast is None or slow is None:
                return HOLD
            if not (fast > slow and k * 10000 > slow * (10000 + p["entry_bps"])):
                return HOLD
        spend = (e * p["buy_pct"]) // 100
        waiting = sum(v[1] for v in self.pending.values() if v[0] == "buy")
        if spend > self.balance - waiting or spend <= 0:
            return HOLD
        self.pending[asset] = ("buy", spend, t)
        return {"action": "buy", "pct": p["buy_pct"]}

    def _maybe_exit(self, asset, k, e):
        p = self.p
        if p["min_hold_steps"] > 0 and self.step - self.fill_step.get(asset, -10**9) < p["min_hold_steps"]:
            return HOLD
        closes = self.closes[asset]
        # Hard stop and trailing stop first.
        entry = self.entry_open.get(asset)
        if entry is not None and p["stop_bps"] > 0 and k * 10000 <= entry * (10000 - p["stop_bps"]):
            if p["reentry_block_steps"] > 0:
                self.blocked_until[asset] = self.step + p["reentry_block_steps"]
            return self._sell(asset, e, 100)
        peak = self.peak_close.get(asset)
        if peak is not None and p["trail_bps"] > 0 and k * 10000 <= peak * (10000 - p["trail_bps"]):
            if p["reentry_block_steps"] > 0:
                self.blocked_until[asset] = self.step + p["reentry_block_steps"]
            return self._sell(asset, e, 100)
        if len(closes) >= p["slow_n"]:
            fast = _sma(closes, p["fast_n"])
            slow = _sma(closes, p["slow_n"])
            if fast is not None and slow is not None and p["exit_mode"] == "cross":
                if fast < slow or k * 10000 < slow * (10000 - p["exit_bps"]):
                    return self._sell(asset, e, 100)
        return HOLD

    def _sell(self, asset, e, pct):
        want = (e * pct) // 100
        q = (want * QTY) // self.latest[asset]
        left = self.qty.get(asset, 0)
        if q <= 0 or left <= 0:
            return HOLD
        if q > left:
            q = left
        self.pending[asset] = ("sell", q, self.last_t)
        return {"action": "sell", "pct": pct}


def make_bot(params=None):
    return Bot(params)


def main():
    """Answer every line on stdin with one decision line on stdout, flushed at
    once, until end of input. An unreadable line is answered hold, so the bot
    stays in lockstep whatever comes."""
    bot = Bot(PARAMS)
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
