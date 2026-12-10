# 58. L2-b books zipline's cash in the minor unit

- Status: Accepted
- Date: 2026-12-10
- Spec: §8.1, §5.6.1, §5.6.15, §9.7, INV-06

## Context

8.1's L2-b row compares the engine and zipline 3.2.1 with the `zipline` preset's own costs: 5 bp slippage, a commission of 0.001 a share and the same-bar volume cap. Its tolerance is a daily NAV within 1e-6 relative and every fill quantity equal.

The engine books money in integer minor units: each fill's amount and each cost component is rounded once, half away from zero (5.6.1, INV-06). zipline carries cash as a float and rounds none of it (`finance/ledger.py`). L2 already runs on prices of two decimals "so that every amount lands on a cent as the engine's books do" (#924 Decisions, 8). Slippage and a per-share commission take a fill's amount off the cent again.

On synthetic `small` the first L2-b run read:

- US: every fill quantity equal, and the NAVs apart by at most 0.2961 (relative 2.19e-6), each session's change within one cent per fill.
- KR: one share of KR:T00112 apart. Decided 2019-08-30 at the close 2,245, with 14,350 held and a tenth of the value as the target:
  - the engine's 248,768,475 won gives 0.1 × 248,768,475 ÷ 2,245 = 11,081.0011 and an order of −3,268;
  - zipline's 248,768,426.5 gives 11,080.9990 and an order of −3,269.

  The share stayed apart until the instrument was sold in October, 20 sessions beyond 1e-6.
- The cap bound the same number of fills on both sides: KR 33, US 1.

9.7 accepts a fix that adds to `KNOWN_DIFFERENCES.md` only with an ADR.

## Decision

- While L2-b runs, the test side rounds each amount that enters zipline's cash to the currency's minor unit, by the rule the engine's run used for it (`round_minor`: half away from zero, a value 1e-6 of a minor unit short of a half taken as the half; the preset's `money_rounding_rules = half_up`).
- The rounding acts at the one place all of zipline's cash passes (`Ledger._cash_flow`), in `parity.l2` alone, and is removed when the run ends. Nothing else of zipline changes (#1090 Decisions, 1).
- The entry in `KNOWN_DIFFERENCES.md` says this is a difference of design, not a defect of either engine. The entry and the evidence file carry the unrounded run's numbers beside the rounded run's.
- The test asserts the hand calculation of the 2019-08-30 order (#1090 Decisions, 2).
- L2-b's tolerance stays as 8.1 has it.
- Should a difference beyond the tolerance remain with the rounding in place, the zipline side is not changed again: the work stops and asks, with the hand calculation.

## Considered options

- **A wider NAV tolerance.** It still fails once a share count flips. Leaving the flipped sessions out would remove the part of the run the volume cap acts on.
- **A tolerance per session, one minor unit per fill.** It explains the US run, but the KR share flip still needs an exception of its own.

## Consequences

With the rounding in place, on synthetic `small`:

- KR: the NAVs and every fill agree exactly.
- US: every fill agrees, and the NAVs agree within 1.06e-15 relative.

The comparison no longer tests zipline's own cash arithmetic. That was never the engine's rule to match.

Where the rounding cannot be the engine's entry by entry:

- zipline passes a session's dividends, and a day's split leftovers, to `_cash_flow` as one sum.
- `parity.l2.handle_split` has already rounded a leftover to two decimals.

The engine rounds each entry once. On `small` every cash dividend is on the minor unit and no L2-b holding meets a split fraction, so the two agree there. Data off the minor unit could differ by a minor unit.
