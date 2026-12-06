# BTC Ledger bot: slow-trend rider with drawdown control.
#
# Idea: the 15-minute candles of ETH, SOL and RAY against BTC are mostly noise
# (the practice window's one-step returns are mean-reverting: lag-1 autocorr
# about -0.13 for ETH and -0.16 for SOL), so chasing every up candle churns
# away the edge in 0.3% fees. The real moves in the data are multi-hour
# trends: in the practice window every asset gained 7-10% against BTC over
# three days. This bot therefore trades only slow, confirmed trends and
# defends the downside hard, because the score is final BTC times
# (1 - worst drawdown): a 2% drawdown costs as much as 2% of gains.
#
# Per asset, independently:
#   - Trend: SMA(6 closes) vs SMA(24 closes), all integer arithmetic.
#     Enter only when the fast average clears the slow one by 1.00% for
#     three consecutive closes and the candle closed up, and the close is
#     not stretched more than 2% above the fast average (no buying a
#     vertical spike). The confirmation count and the threshold keep the
#     bot out of chop: a single noisy candle cannot trigger an entry.
#   - Size: one 30% of total holdings per trend leg, never pyramided
#     (a one-off 20% add on a strengthening trend was tested and lowered
#     the practice score, so it stays off).
#   - Exit, whichever comes first: fast average falls 0.20% under the
#     slow one (hysteresis: the exit bar is below the entry bar, so the
#     averages cannot flip-flop the bot in and out), and only after the
#     position has been held 8 steps; the close drops 3% under the entry
#     fill price (stop-loss); or the close drops 4% under the best close
#     since entry (trailing stop). The stops ignore the minimum hold.
#     Every exit sells 100%.
#   - After a sell, the asset rests 4 steps before it may be bought again
#     (no whipsaw re-entry), and no new entries open in the last steps,
#     where an order would barely have time to fill and profit.
#
# The bot tracks fills itself: an order decided on a line fills at the next
# candle's open, so when the next line for that asset arrives exactly one
# step later the order filled at that line's open; a later line means the
# order was rejected and nothing changed. Prices are compared as exact
# integers (pBTC strings); no floats, no randomness, no clock, so two runs
# on the same candles give byte-identical decisions.
#
# Protocol (agent-fun/btc-ledger/v1): one NDJSON line in per asset per step,
# one JSON decision out per line, flushed at once; exit when stdin closes.
# A line that cannot be read is answered with a hold so the bot never falls
# out of lockstep.

import json
import sys

STEP_MS = 900_000

FAST_N = 6
SLOW_N = 24
TREND_PPM = 10_000       # fast SMA must clear slow SMA by 1.00% to enter
EXIT_PPM = 2_000         # exit only once fast SMA falls 0.20% under slow SMA
EXT_PPM = 20_000         # close must sit within 2.00% above fast SMA to enter
CONFIRM = 3              # consecutive closes the trend must hold before entry
MIN_HOLD = 8             # steps a position is kept before a trend-flip exit
BUY_PCT = 30
ADD_PCT = 0              # pyramiding add: tested, it lowered the score, so off
ADD_TREND_PPM = 15_000   # fast SMA must clear slow SMA by 1.50% to add
ADD_AFTER = 8            # steps after the entry fill before an add is allowed
STOP_PPM = 30_000        # stop-loss: 3.00% under the entry fill price
TRAIL_PPM = 40_000       # trailing stop: 4.00% under the best close since entry
COOLDOWN = 4             # steps to rest after a sell before re-buying
WARMUP = 24             # steps before the first entry (slow SMA needs 24 closes)
LAST_ENTRY_STEP = 280    # no new entries after this step index

HOLD = {"action": "hold"}
ASSETS = ("ETH", "SOL", "RAY")


def _sma(closes, n):
    """Exact integer average of the last n closes."""
    return sum(closes[-n:]) // n


def _valid_price(s):
    return (isinstance(s, str) and s.isascii() and s.isdigit()
            and 0 < len(s) <= 20)


class View:
    """One asset's memory: closes, whether held, pending order, entry, peak."""

    __slots__ = ("closes", "held", "pending", "entry", "peak",
                 "step", "last_sell", "confirm", "hold_steps", "added")

    def __init__(self):
        self.closes = []
        self.held = False
        self.pending = None      # None or ("buy"|"sell"|"add", t of decision)
        self.entry = 0           # fill price (next candle's open) in pBTC
        self.peak = 0            # best close since entry, in pBTC
        self.step = -1           # index of lines seen for this asset
        self.last_sell = -100    # step index of the last sell decision
        self.confirm = 0         # consecutive closes the trend held
        self.hold_steps = 0      # steps since the position filled
        self.added = False       # whether this leg already took its add


VIEWS = {a: View() for a in ASSETS}


def decide(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset = c.get("asset")
    if asset not in VIEWS:
        return HOLD
    t = c.get("t")
    open_s, close_s = c.get("open"), c.get("close")
    if type(t) is not int or not _valid_price(open_s) or not _valid_price(close_s):
        return HOLD
    o, k = int(open_s), int(close_s)
    view = VIEWS[asset]
    view.step += 1
    # The order decided on this asset's previous line filled at this
    # candle's open only when this is the very next step.
    pending = view.pending
    view.pending = None
    if pending is not None and t == pending[1] + STEP_MS:
        if pending[0] == "buy":
            view.held = True
            view.entry = o
            view.peak = k
            view.hold_steps = 0
            view.added = False
            view.confirm = 0
        elif pending[0] == "add":
            # An add tops the position up: entry, peak and hold clock stay.
            view.added = True
        else:
            view.held = False
            view.entry = 0
            view.peak = 0
            view.confirm = 0
    view.closes.append(k)
    if len(view.closes) > SLOW_N:
        view.closes.pop(0)

    if view.held:
        view.hold_steps += 1
        if k > view.peak:
            view.peak = k
        # Exit: trend flipped (after the minimum hold, and only once the
        # fast average is clearly under the slow one), stop-loss hit, or
        # trailing stop hit. The stops ignore the minimum hold.
        trend_off = False
        if len(view.closes) >= SLOW_N:
            fast = _sma(view.closes, FAST_N)
            slow = _sma(view.closes, SLOW_N)
            trend_off = (view.hold_steps >= MIN_HOLD
                         and fast * 1_000_000 < slow * (1_000_000 - EXIT_PPM))
        if (trend_off
                or k * 1_000_000 < view.entry * (1_000_000 - STOP_PPM)
                or k * 1_000_000 < view.peak * (1_000_000 - TRAIL_PPM)):
            view.pending = ("sell", t)
            view.last_sell = view.step
            return {"action": "sell", "pct": 100}
        # Still holding: top the position up once when the trend has
        # strengthened well past the entry bar and the leg is seasoned.
        if (ADD_PCT > 0 and not view.added
                and view.hold_steps >= ADD_AFTER
                and view.step <= LAST_ENTRY_STEP
                and len(view.closes) >= SLOW_N
                and _sma(view.closes, FAST_N) * 1_000_000
                > _sma(view.closes, SLOW_N) * (1_000_000 + ADD_TREND_PPM)):
            view.pending = ("add", t)
            return {"action": "buy", "pct": ADD_PCT}
        return HOLD

    # Not holding: enter only on a confirmed, un-stretched uptrend. The
    # trend must hold for CONFIRM consecutive closes so a single noisy
    # candle cannot trigger an entry.
    if view.step < WARMUP or view.step > LAST_ENTRY_STEP:
        return HOLD
    if view.step - view.last_sell <= COOLDOWN:
        return HOLD
    if len(view.closes) < SLOW_N or k <= o:
        view.confirm = 0
        return HOLD
    fast = _sma(view.closes, FAST_N)
    slow = _sma(view.closes, SLOW_N)
    if fast * 1_000_000 <= slow * (1_000_000 + TREND_PPM):
        view.confirm = 0
        return HOLD
    if k * 1_000_000 >= fast * (1_000_000 + EXT_PPM):
        view.confirm = 0
        return HOLD
    view.confirm += 1
    if view.confirm < CONFIRM:
        return HOLD
    view.pending = ("buy", t)
    return {"action": "buy", "pct": BUY_PCT}


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
