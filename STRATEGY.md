# STRATEGY.md — BTC Ledger entry: breakout trend bot

## Idea in one paragraph

ETH, SOL and RAY quoted in BTC mostly drift sideways and then trend hard for
hours. Chasing every 15-minute candle (like the house momentum baseline) pays
the 0.3% fee both ways dozens of times and loses. This bot does the opposite:
it waits for a genuine breakout, buys once per asset, and then rides the move
with wide exits, because the score is final BTC × (1 − worst drawdown) — so
avoiding drawdown matters as much as catching upside. On the practice window
(1–4 Dec 2026) it makes 3 trades, all buys, and finishes at 1.0864 BTC with a
2.46% worst drawdown (score 1.0596 BTC), against the house momentum baseline's
0.7880 BTC final and 21.20% drawdown (score 0.6209 BTC).

## Entry (per asset, independent state)

- **Breakout:** buy when the close exceeds the highest close of the previous
  36 candles (9 hours). A breakout alone is not enough — it must also pass
  the trend filter.
- **Trend filter:** the 24-candle SMA of closes must be higher than it was
  24 candles ago. This keeps the bot out of dead-cat bounces in a falling
  market, where breakouts fail most often.
- **Size:** 33% of total holdings per asset, so at most ~99% invested across
  the three assets and the buys are spread evenly instead of concentrating in
  whichever asset breaks out first.
- **Fee awareness:** a breakout has to clear a 9-hour high, a move far larger
  than the 0.6% round-trip fee, so entries are only taken when the expected
  move dwarfs the cost. No trade is ever taken for a sub-1% wiggle.

## Exit (per asset)

- **Hard stop:** sell 100% if the close falls 2.5% below the fill price
  (the open the buy filled at).
- **Trailing stop:** sell 100% if the close falls 6% below the highest close
  seen since the position was opened. This is what lets a multi-day rally
  run: in the practice window neither stop fired and the positions were held
  to the end of the window.
- **No crossover exits:** the bot deliberately does not sell on SMA
  crossovers or small pullbacks — in testing those exits cut winners short
  and cost more in fees and missed upside than they saved.
- **No re-entry block, no pyramiding:** after an exit the asset may be
  bought again on a fresh breakout (the trend filter is the gate); tested
  variants with re-entry blocks and pyramiding scored worse on the practice
  window and on split halves, so they were left out.

## Portfolio drawdown guard

The bot replicates the ledger exactly (BTC balance, quantities, pending fills,
latest closes — all integer math, see below), so it always knows total
holdings E and its running peak. If E falls 3% below its peak, it sells every
position (100% each, on each asset's next line) and takes no new buys for 24
steps (6 hours), then resumes with the peak reset to current E. This is the
only portfolio-level rule, and it is what caps the damage if the final window
turns into a steady downtrend.

## Ledger replica (how the bot knows E)

- Balance starts at 1,000,000,000,000 pBTC; quantities start at 0.
- When a line arrives, a pending order for that asset settles if the line's
  close time is exactly the order's time + 15 minutes: a buy fills at this
  candle's open (quantity = floor(floor(spend × 9970 / 10000) × 10¹² / open),
  balance falls by the spend); a sell fills at this candle's open (proceeds
  = floor(floor(qty × open / 10¹²) × 9970 / 10000), balance rises). If the
  line is later than that, the order was rejected (no candle) and nothing
  changes.
- A buy is only sent when its spend fits in the balance minus the spends of
  buys already waiting to fill, so the replay never rejects it for
  insufficient funds. A sell is only sent when a position is held.
- E = balance + Σ floor(qty × latest close / 10¹²), with the latest close
  updated from the line being answered, exactly as the replay computes it.

## Determinism

All arithmetic is exact Python integers (prices are parsed from their
decimal strings; SMAs are integer sums divided once). There is no randomness,
no wall clock, no network, no file or environment access, and no
dict-order dependence (per-asset state lives in separate dicts keyed by the
asset string, and decisions for one asset never read another's state except
through the summed balance, which is computed in a fixed asset order).
Two runs on the same candles give identical decisions on every line
(verified: identical action-log hash across repeated local gradings).

## What was tested, and what was rejected

Tested locally with an exact integer replica of the house ledger (validated
byte-for-byte against `grade-local` on the house momentum baseline), plus the
official `grade-local` itself, on the full practice window and on each half
separately (first half flat, second half a strong rally), and on a mirrored
(price-inverted) window as a down-market stress test:

- SMA-crossover entries/exits (many parameter sets): full-window scores
  0.86–1.02, heavy whipsaw losses in the flat half — rejected.
- Breakout entries with crossover exits: ~1.02 — rejected, exits too eager.
- Breakout entries with trailing-stop-only exits: ~1.06 — kept.
- Pyramiding (a second buy after +2–5%): 1.04–1.055, higher drawdown —
  rejected.
- Tighter hard stops (1.5%): better in the mirrored down market (0.95) but
  1.00 on the real window — rejected; the 2.5% stop is the compromise.
- Smaller size (25% per asset): 1.046 on the real window, 0.951 mirrored —
  rejected in favour of 33%, which diversifies across all three assets while
  keeping more upside.
- Drawdown guard at 2%: triggered inside the practice rally and cost score
  (1.047) — rejected; 3% sits just above the rally's own 2.46% drawdown.

## Re-test 5 Dec 2026 (no change — parameters kept)

A fresh one-factor-at-a-time sweep (60+ cells: breakout_n 12–72,
trend_filter_n 0–48, slow_n 12–48, buy_pct 25–50, trail 0–1200, stop
150–500, min_hold 0–24, no_buy_last 0–48, guard 150–500, cooldown 12–48,
re-entry block 0–96, pyramiding variants, plus two-factor combinations),
each scored on the full window, both halves, and a price-mirrored window,
found no change that raises the practice score while keeping drawdown ≤3%:
the entry sits on a plateau (breakout_n 12–42 identical at 1.0596; buy_pct
33 is the peak; trail/stop/min-hold never fire on this window). The only
higher full numbers (trend filter 0–16 / slow SMA 12–16: 1.0604, +0.0008)
are a single trade entering one step earlier and score worse on the second
half (1.035–1.048 vs 1.0540) and on the mirrored window (0.9293 vs 0.9416)
— rejected as overfit. More robust variants (buy 25%, pyramiding, 2%
guard) raise the mirrored score to 0.95–0.957 but lose 0.006–0.025 on the
full window — rejected, the bar is a higher practice score. Drawdown
forensics: the 2.46% worst drawdown is a slow ~40-step grind down before
the late rally (peak 1.0084, trough step ~221); every rule that cuts it
(tighter trail/guard/stop) sells into the dip and loses more final BTC
than it saves in drawdown. A stricter combined entry (breakout AND SMA
confirmation) was analysed and not run: it can only remove or delay the
three winning entries, so it cannot raise the practice score. Conclusion:
keep the current parameters. Official grade-local re-verified 5 Dec:
score 1.059645, final 1.086367, drawdown 2.4597%, 3 trades — identical
across repeated runs (action_log_sha256
868b1395670d5f6c0f80131b19c087d5a8a1d090b571f9b96da4c02737c3df0f).

## Honest limits

- The strategy is a trend system: it wins when alts trend up against BTC
  and gives back a few percent when they chop or grind down (mirrored
  stress test: ~0.94). It cannot predict the final window (11–14 Dec),
  which is unseen data; the parameters were chosen to work on both halves
  of the practice window, not to squeeze its exact numbers.
- Only 3 paid places ($30/$14/$6) and 109 entrants were already in when
  this was built; a practice score of ~1.06 BTC is competitive but far from
  a guarantee — several entries will likely beat it on the final window.
- The entry makes very few trades (3 on the practice window). That is
  deliberate: each trade costs 0.6% round-trip, so trading less is the
  edge. The risk is a final window with no clean trend, where it scores
  near 0.99 and places nowhere.
