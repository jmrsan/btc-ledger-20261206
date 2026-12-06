# STRATEGY.md — BTC Ledger bot: slow-trend rider with drawdown control

## What the bot does

The bot trades ETH, SOL and RAY against BTC on 15-minute candles, starting
from 1 BTC. It is a slow trend-follower, not a scalper, because the score is
**final BTC × (1 − worst drawdown)**: a 2% drawdown costs exactly as much as
2% of gains, so avoiding drawdowns matters as much as catching moves.

## Why slow trends

Measured on the practice window (1–4 Dec 2026, 288 steps):

- One-step returns of the three assets against BTC are mostly noise and
  slightly **mean-reverting** (lag-1 autocorrelation about −0.13 for ETH,
  −0.16 for SOL). An up candle is followed by another up candle less than
  half the time. Chasing every up candle churns away the edge in the 0.3%
  fee per trade — the house momentum baseline does exactly that and scores
  0.62 BTC on practice with 440 trades.
- The real moves are multi-hour trends: over the same three days every
  asset gained 7–10% against BTC. A slow filter catches those legs while
  ignoring the 15-minute noise.

## Rules (per asset, independent)

- **Trend:** SMA(6 closes) vs SMA(24 closes), all exact integer
  arithmetic on the pBTC prices. Enter only when the fast average clears
  the slow one by **1.00% for three consecutive closes**, the candle closed
  up, and the close is not stretched more than 2% above the fast average
  (no buying a vertical spike). The threshold and the confirmation count
  keep the bot out of chop.
- **Size:** one buy of **30% of total holdings** per trend leg.
- **Exit, whichever comes first:** the fast average falls 0.20% under the
  slow one (hysteresis — the exit bar sits below the entry bar, so the
  averages cannot flip-flop the bot in and out), and only after the
  position has been held 8 steps; the close drops 3% under the entry fill
  price (stop-loss); or the close drops 4% under the best close since
  entry (trailing stop). The stops ignore the minimum hold. Every exit
  sells 100%.
- **Discipline:** after a sell the asset rests 4 steps before it may be
  bought again; no new entries in the first 24 steps (the slow average
  needs 24 closes) or after step 280, where an order would barely have
  time to fill and profit. When no asset trends, the bot sits in BTC.
- **Fills:** an order decided on a line fills at the next candle's open,
  so the bot records the entry price from the open of the confirming line
  and flips its held flag only when that line arrives exactly one step
  later; a later line means the order was rejected and nothing changed.

## What was tested and rejected

- Pyramiding (one extra 20% buy when the trend strengthened after entry):
  lowered the practice score, so it is off.
- Looser entry bars (0.20% / 0.50% trend, 1-step confirmation) and faster
  averages (3/12): more trades, more whipsaw losses, lower score.
- Stricter bars (1.50% / 2.00% trend, 5-step confirmation): too few
  trades, the big leg is entered too late or missed.
- Tighter stops (2% / 2.5%): no material change; wider stops (6% / 8%):
  no material change. The exits that matter are the trend-flip exits.

## Practice results (local replay implementing the spec's exact integer rules)

| Bot | Score (BTC) | Final BTC | Worst DD | Trades |
|-----|-------------|-----------|----------|--------|
| This bot | **1.0321** | 1.0508 | 1.78% | 5 |
| House momentum baseline | 0.6209 | 0.7880 | 21.20% | 440 |
| Buy-and-hold ETH (reference) | 1.0689 | 1.0886 | 1.81% | 1 |
| Hold only (no trades) | 1.0000 | 1.0000 | 0% | 0 |

The buy-and-hold reference scores higher on this window only because the
practice window happened to trend up for all three assets; it is a
directional bet that would give the move back in a down window. This bot
adapts: it rides an uptrend when one exists and sits in BTC when none
does, which is the robust shape for an unseen final window (11–14 Dec).

## Determinism and limits

Pure standard library, exact integer arithmetic, no randomness, no clock,
no network, no files. Two runs on the same candles give byte-identical
decisions. A malformed line is answered with a hold so the bot never falls
out of lockstep. It exits cleanly when stdin closes.
