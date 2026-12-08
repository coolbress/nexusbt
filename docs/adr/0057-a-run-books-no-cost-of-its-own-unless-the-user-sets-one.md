# 57. A run books no cost of its own unless the user sets one

- Status: Accepted
- Date: 2026-12-08
- Amends: [ADR 0008](0008-costs-are-cash-debits-provisional-basis-points-until.md)
- Spec: §5.6.8, §3.7, §3.9, §3.11, §4.4, §4.7, §6.6, R-61

## Context

ADR 0008 made a fixed number of basis points per market the default cost until the cost tables were verified: `provisional`, KR 5 bp to buy and 25 bp to sell, US 5 and 5, numbers the engine held in its market rules packs, with "provisional costs" on the report. #764 (2026-11-25) kept that default and put the ½ spread and the impact in `realistic` only.

Two things made the engine-held number wrong. Taxes were already the user's (`[taxes] profile` defaults to `none`, "the engine has no built-in tax rates"), and one number is wrong over a long history, where the rates changed: the shipped table's rows for the tax on a KOSPI sale run from 50 bp in 1995 to 15 bp in 2025 (rows not yet checked against their sources). What made a default of zero dangerous is a reader who does not know the costs are missing; a line on every result answers that.

The shipped cost table `default_v1.csv` holds the statutory charges as dated rows (KR sale tax, US Section 31 fee), 48 rows, none of them `verified = true` on 2026-12-08.

The owner decided the rule on 2026-11-27 and 2026-11-28 (#841) and its details on 2026-12-08 (#1085 Decisions). It replaces the provisional half of ADR 0008 (costs stay cash debits) and the first part of #764's decision of 2026-11-25 on the default cost profile.

## Decision

- With no cost setting, a run books no commission, spread or impact: `[costs] profile` defaults to `none`. No market rules pack and no resource file holds a commission, spread or impact number that a run uses without the user naming it (#841, 2026-11-27).
- A charge the law sets for everyone, which the engine holds as dated rows keyed by market, date and kind of instrument, is booked on top of whatever profile is chosen, where its row is `verified = true`; `[costs] statutory` (default `true`) turns it off, and `preset="zipline"` sets it to `false` (#841, 2026-11-28; #1085 Decision 5). Under `realistic` the user's table stands in for those rows, so a charge is booked once (#1085 Decision 6).
- Every result's `costs` line says which costs are in it: the user's own costs set or not, statutory charges booked or not and why; every result shows the break-even cost; the cost-sensitivity lines appear only when the user set costs (#841, 2026-11-28; #1085 Decision 2).
- The profile `provisional` is renamed `bps`, merged with the fixed-bp profile of the same name, and books its own component `bps` (#1085 Decisions 2 and 8). Nothing is released, so no alias is kept.
- E22 (`ProvisionalCostWarning`) is retired; its number is not reused (#1085 Decision 7).

## Considered options

- **Keep `provisional` as the default** (ADR 0008, #764). Every KR result carries a fixed 5/25 bp whatever the year, a number no user chose and no source gives.
- **Book nothing at all by default**, the statutory charges included (#841, 2026-11-27, narrowed the next day). It leaves a known, public amount out of every KR result.

## Consequences

A run with no cost setting gives different numbers from before: higher returns, by the old 5/25 bp. A user gets the old numbers back by writing them: `costs=nx.costs.bps(by_market={"KR": (5, 25), "US": (5, 5)})`, or `[costs] profile = "bps"` with `[costs.bps] KR = {buy = 5, sell = 25}` and `US = {buy = 5, sell = 5}`. Until #844 verifies the statutory rows, the result says that no statutory charge is booked. The golden case G-01, built on the 5 bp buy cost, is rewritten.
