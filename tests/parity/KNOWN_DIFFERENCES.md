# Known differences from zipline 3.2.1

Spec 8.1: zipline's known bugs are not taken as the answer. A difference listed here is not a
parity failure; when the two engines differ elsewhere, the hand calculation (T-25) decides.

## zipline bugs worked around in `tests/parity`

- `InMemoryDailyBarReader.get_value` reads `self.frames`, which the class never sets (it keeps
  `_frames`). `parity.bundle.ScaledDailyBarReader` gives it `frames`.
- Three more of the same reader, met when L2-a runs an algorithm over it through a
  `DataPortal` (#924); `ScaledDailyBarReader` overrides each:
  - `last_available_dt` indexes the calendar object (`self._calendar[-1]`), which has no
    index: the reader's last session instead;
  - `get_value` is given an `Asset` by the `DataPortal` and looks it up among `int` sid
    columns: the sid instead;
  - `get_last_traded_dt(asset, dt)` gives the asset's last close over all sessions, one after
    `dt` included, so a price forward-filled at `dt` could come from the future: the last
    close on or before `dt` instead.
- zipline's daily bundle stores a price as `round(price x 1000)` cast to a uint32. Its
  `winsorise_uint32` checks the price before the x 1000, so a price past about 4,294,967 is
  cast out of range without an error and read back wrong (the value depends on the platform).
  An instrument whose prices pass that is kept with a per-instrument price scale
  (x 1/10^n), undone by `ScaledDailyBarReader`; the evidence file lists the scaled instruments
  as a limit of the comparison (RV-Q08).

- A cash distribution that goes ex after an instrument's last priced bar (#924 Decisions, 4):
  zipline 3.2.1 pays it to the holding, then closes the holding at its `auto_close_date` at
  the last price, which does not take the distribution off: the same money twice. The engine
  books it and a terminal value of what is left (spec 5.6.13 (c), G-55: 10 shares, last close
  15.13, a liquidating 15.10, 151.30 in all, where zipline gives 302.30). `parity.bundle`
  does not give such a distribution to zipline, so both give 151.30. On `small`, 13 of them
  (KR 5, US 8), all `return_of_capital`.

- A cash dividend whose pay date is on no session (#924 Decisions, 7 (b)): zipline 3.2.1
  pays only in the session whose date is the pay date (`PositionTracker.pay_dividends`), so
  it never pays one whose pay date falls on a weekend or a holiday; the engine pays it in the
  first session on or after it (5.6.11). On `small`'s US, about 241 of 582 cash events. The
  bundle gives the ex-date as the pay date, which is a session.

- The fraction of a share a split leaves (#924 Decisions, 10): zipline 3.2.1 pays it at the
  position's cost basis (`finance/position.py`, `Position.handle_split`: `return_cash =
  round(float(fractional_share_count * new_cost_basis), 2)`); the engine pays it at the
  previous close, `frac·prev_close_raw/ρ` (5.6.10). 4 shares of US:T00110 bought at 249.84, a
  1-for-10 reverse split on 2015-06-30, previous close 272.75: 0 shares, and 0.4 x 272.75 x 10
  = 1,091.00, where zipline pays 0.4 x 249.84 x 10 = 999.36. `parity.l2.handle_split`
  replaces that one calculation with the previous close while L2 runs; the L2-c evidence
  counts the fractions so settled (US 2, KR 0 on `small`).

## Differences in meaning

- Cash in the currency's minor unit (#1090 Decisions, 1; ADR 0058). A difference of design,
  not a defect of either engine. The engine books money in integer minor units, each fill's
  amount and each cost component rounded once, half away from zero (5.6.1, INV-06); zipline
  3.2.1 carries cash as a float and rounds none of it (`finance/ledger.py`). With L2-b's 5 bp
  slippage and commission of 0.001 a share a fill's amount no longer lands on a cent, and on
  synthetic `small` the unrounded run read: US, every fill quantity equal and the NAV apart by
  at most 0.2961 (relative 2.19e-6), each session's change within one cent a fill; KR, one
  share of KR:T00112 apart. Decided 2019-08-30 at the close 2,245 with 14,350 held, a tenth of
  the value: the engine's 248,768,475 won gives 0.1 x 248,768,475 / 2,245 = 11,081.0011 and an
  order of -3,268; zipline's 248,768,426.5 gives 11,080.9990 and -3,269, and the share stayed
  until the instrument was sold in October (20 sessions beyond 1e-6). While L2-b runs,
  `parity.l2` rounds each amount entering zipline's cash (`Ledger._cash_flow`) by the engine's
  rule: KR's NAV and fills then agree exactly, and US's NAV within 1.06e-15 relative. The
  evidence file carries both runs' numbers. Its limit: zipline passes a session's dividends,
  and a day's split leftovers, to `_cash_flow` as one sum, and `parity.l2.handle_split` has
  already rounded a leftover to two decimals, where the engine rounds each entry once. On
  `small` every cash dividend is on the minor unit and no L2-b holding meets a split
  fraction, so the two agree there; data off the minor unit could differ by a minor unit.

- A dividend owed between its ex-date and its pay date (#924 Decisions, 7 (a)): zipline 3.2.1
  leaves it out of `portfolio_value` until it pays it (`Ledger.process_dividends`), and
  `order_target_percent` sizes from that value; the engine's NAV and `decision_value` hold
  the receivable from the ex-date (5.6.9). Example: 20 shares at 4.77, 95.40 owed for the 15
  days to the pay date: the NAVs differ by 95.40 and a decision in those days is sized from
  two values. With the ex-date as the pay date (`parity.bundle`) zipline earns and pays in one
  step: the NAVs and quantities agree, and the cash balance differs until the pay date.

- `window_safe` (#252 Decisions, 2026-11-19): `nexusbt.compat.zipline` takes the attribute and
  gives it no meaning; the engine's E17 degree rule alone refuses a Factor read over a window
  (a price level is refused, a ratio and a rank of prices pass). zipline refuses by the flag, so
  a ratio `CustomFactor` without it passes in the engine and is refused by zipline.
- Spec 8.1 lists the others it knows, compared around as it says: missing values under Filter
  `~`, tie-breaking of `top` and `rank("ordinal")` (compared with `tiebreak = "id"`), and `VWAP`
  with a NaN close and a volume.
- A built-in window short of a full window (#868, spec 3.4): by default the engine's `SMA`,
  `AnnualizedVolatility`, `VWAP` and `RSI` are NaN until their window is full (`min_periods`
  = W, W − 1 differences for `RSI`); zipline gives a value from one observation. L1-a builds
  the engine's terms at `min_periods = 1`, zipline's rule, so they compare cell for cell.
- `MaxDrawdown` (#253 Decisions, 2026-11-18, PR #546): the engine divides the drop by the
  running peak, as spec 3.4 says; zipline 3.2.1 divides by the trough. Not compared; the golden
  case in `tests/golden/factors/` holds the engine's.

## Found by L1-d (ADR 0046, #253)

The test computes both rules from the input values, never from either engine's output, and
fixes for each case and market the cells compared and left out (`L1D_EXPECTED`).

- `quantiles`: the engine's bucket is 5.4.3's mean-rank `ceil(r q / n)`, 1..q; zipline's is
  `pandas.qcut` on the values, 0..q-1, and stops the pipeline when two edges are equal. Cells
  the two buckets differ on are left out.
- `percentile_between`: the engine's mean-rank percentile (5.4.2) against zipline's values
  between numpy's linear percentiles; cells on different sides of a bound are left out.
- `zscore`: the engine adds in the 5.3.10 order, numpy pairwise; compared within L1-a's
  tolerance.
- `rank(groupby=)`: groups are `quantiles`, so a cell can be in another group on each side; the
  cells whose rank in their group differs between the two groupings are left out. zipline ranks a group with a NaN cell as all
  NaN (scipy's `rankdata`), so both sides pass `mask=x.notnan()`.
- A Filter outside its mask is unknown in the engine (3.3) and false in zipline: compared as the
  set of true cells.
- An instrument on its last session is in the engine's cross-section and not in zipline's;
  zipline's rules are computed without it, and `zscore` leaves that session out when its x is
  finite.
- zipline reads a price as uint32 x 0.001, not always the nearest double of the 3-decimal price,
  and some KR closes carry the generator's 1-ULP wobble (4.8 (5)): a value within a rounding of
  another (1e-14) and not equal to it can change order, and is left out of the cases that order.

## Found by L1 (ADR 0045, spec 8.1, #252)

`tests/parity_compare/test_L1.py` computes each set from the package's corporate actions and
calendar, and fixes for each case and market the cells compared, compared through m, and left
out (`EXPECTED`); the evidence file carries them, with `n_values`, the finite pairs held to
the tolerance (a cell NaN on both sides is compared and agrees).

- (A) The day before an ex-date: zipline's value for D carries the adjustments effective at
  D; the engine row `prev_session(D)` is fixed before them (ADR 0044). Compared, not left out:
  a price level as the engine's x that session's price factor m = zipline (split factors only
  for the cases read from the bundle without dividends), a ratio as it is, `close > X` as the
  engine's close x m > X.
- (B) Terms not known at the row: in row t's window the engine uses the version of an event
  known at `cutoff(t)`: none before its terms are published (5.3.4), and for an amended or
  cancelled event the version known then (5.3.3a); zipline applies the final version from the
  ex-date. A cell whose rows hold, after their first, the ex-date of an event not yet final
  at the row's decision is left out (for the cases read without dividends, share events
  only; `lag_k` reads k + 1 rows).
- (C) A Filter on a missing input, `close > X` on a halted bar: unknown in the engine, false in
  zipline, the kind of `~`'s. Left out.
- Not a difference: the engine's rows on and after an instrument's last session have no
  zipline row (zipline's D is the next session, when the asset is gone). Their number is
  fixed (`ENGINE_ONLY`) and they are not compared.
