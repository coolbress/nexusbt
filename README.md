# NexusBT

> **Event-driven where it matters, vectorized where it scales. You just snap the blocks together.**

NexusBT is an open-source (Apache-2.0) backtesting and screening engine for
equity factor research on daily bars. It reads a data package in the
[TDS](docs/tds/tds-v1.4.md) format by path, computes factors for every
instrument and every date at once, and simulates the account session by
session in event order: orders, fills, costs, taxes, corporate actions,
dividends, delistings, shorting and FX. One strategy file gives factor
evaluation, a backtest, today's screen and a paper book. Korean translation:
[README.ko.md](README.ko.md).

## Status

The first milestones are being built: M1 (data, factors, screening) and M1b, a
thin backtest that runs end to end (one market, long only, no costs). On `main`
today, on synthetic data: the `tds` checker and its CSV import; opening and
checking a TDS package; `nx.run_pipeline` with the built-in factors over prices;
`nx.screen` of a factor; that thin backtest, as `nx.backtest` and `nexusbt
backtest`; saved runs and `nexusbt rerun`; `nexusbt init`, `doctor` and `stubs`.
Not built yet: costs, fundamentals, `nx.evaluate`, paper trading, `nexusbt
bugreport` of a saved run, and the other `nexusbt` commands (`screen` among
them), which stop with `NotImplementedError`. There is no release, and `nexusbt`
on PyPI is a reserved name only: v1 is developed on synthetic data and published
after it passes verification on real Korean and US data. The sections that later
tickets add to this README (evaluating a factor, backtesting a strategy, Korea
and the US together) are not here yet.

## First five minutes

A backtest on made-up data, from nothing. You need `git`,
[uv](https://docs.astral.sh/uv/) and a bash or zsh shell (macOS or Linux); paste
each block as it is. First, get the code and install it, in a folder of your
choice:

```bash
git clone https://github.com/coolbress/nexusbt
uv sync --locked --project nexusbt
```

Then, in the same folder: make a working folder beside the clone, write a demo
snapshot (synthetic KR and US data) into it, look at it, backtest the momentum
strategy [`examples/strategies/mom_kr.py`](examples/strategies/mom_kr.py), and
run that saved run again:

```bash
mkdir nexusbt-demo
cp -R nexusbt/examples nexusbt-demo/
cd nexusbt-demo
source ../nexusbt/.venv/bin/activate
nexusbt init --demo
nexusbt doctor
nexusbt backtest examples/strategies/mom_kr.py
nexusbt rerun "$(ls runs | grep backtest-mom_kr | tail -n 1)"
```

`backtest` prints its first screen: the period, the return and drawdown, what is
not computed yet (`n/a`), what was assumed, and last `run <id>`, the folder it
saved under `runs/`. `rerun` ends with `outputs identical (value, physical)`: the
same values and the same bytes. A `DataProfileWarning [E30] pins` is expected
here and stops nothing. The data is synthetic, so the figures say nothing about
momentum.

**Before you change the strategy:** its two numbers (5 names, an average traded
value above KRW 40 billion) are not a recommendation. They were chosen so that
the run reaches the end of the demo snapshot. With other numbers or another
universe a run may stop partway, usually with error `E13`: a stock you hold is
delisted, its exit value is `unobserved`, and the default `[delisting] policy`
has no value for it. Choose `policy = "lo"` (the low end of its range; with no
range, the holding is lost) or `policy = "hi"` (the high end; with no range, it
keeps its last price) under `[delisting]` in `nexusbt.toml` to run it. It can
also stop with `E18` on a revised dividend.

### Next steps

In the same shell and folder: build a small synthetic snapshot of your own, check
it with `tds check`, and screen with a factor
([`examples/m1_screen.py`](examples/m1_screen.py), which makes its own data in a
temporary folder):

```bash
python -m nexusbt.testing.synth --preset tiny --out snap
tds check snap --level full
python examples/m1_screen.py
```

For data of your own, `tds import csv MAPPING.yaml --out PKG` builds a package
from CSV files; [the data standard](docs/tds/tds-v1.4.md), section 9.5, shows the
mapping file. A package of close prices only, or of adjusted prices, serves
analysis (screening among it), not `backtest`.

## Documentation

| Read | For |
| --- | --- |
| [START-HERE.md](START-HERE.md) | Where to begin, the order of work, the decisions not to reopen |
| [docs/spec/engine-spec-v3.4.md](docs/spec/engine-spec-v3.4.md) | The engine spec, with a [Korean translation](docs/spec/engine-spec-v3.4.ko.md). **The single source of truth**: if anything disagrees with it, the spec wins |
| [ARCHITECTURE.md](ARCHITECTURE.md) | The map of the system: layers, code layout, invariants |
| [GLOSSARY.md](GLOSSARY.md) | The words of this project (`CONTEXT.md`, the spec's name for it, links here) |
| [docs/plan/plan.md](docs/plan/plan.md) | Milestones and tickets, with the spec sections and tests for each |
| [docs/adr/](docs/adr/) | The design decisions, one record each |
| [docs/tds/tds-v1.4.md](docs/tds/tds-v1.4.md) | The input data standard, with [examples](docs/tds/tds-examples.md) |
| [docs/design/prototype-results.md](docs/design/prototype-results.md) | Measured prototype evidence |

Public documents are English canonical with a Korean translation (`*.ko.md`),
the spec included (spec OI-45, amended 2026-10-31).

## Public and private

The engine code, the spec, TDS, the documents and the tests are public. A
data producer's data, snapshots and anything made from vendor data never enter
this repository: all test data comes from the synthetic generator (spec §4.8).

## Getting started

```bash
git clone https://github.com/coolbress/nexusbt
cd nexusbt
uv sync --locked   # 1. dependencies, the same command CI runs; the lockfile is used as is
uv run pytest      # 2. tests
```

## Developing

```bash
uv run ruff check . && uv run ruff format .   # lint and format
uv run mypy .                                  # types
uv run pytest                                  # tests
uv build                                       # build
```

CI runs each of these as a separate check, plus a secret scan and CodeQL.
Pass them locally first. The list of required checks is the repository's
ruleset, so it is not repeated here.

## Releasing

This path applies when this project publishes a package on PyPI;
what it gives people is recorded in
[`docs/agents/product.md`](docs/agents/product.md).

A version tag (`v0.1.0`) publishes this package to PyPI and makes a GitHub
Release, through [`.github/workflows/release.yml`](.github/workflows/release.yml).
No password or token is stored: PyPI trusts the workflow itself. Three
things are set up once, by a person, in a web browser before the first tag;
the steps, in plain words, are in
[`docs/how-to/publish-a-release.md`](docs/how-to/publish-a-release.md).
No tag is pushed before v1 passes real-data verification (see Status).

## Working with Claude Code

`.claude/settings.json` turns on the `Beginner or non-engineer` output style
for everyone who opens this repository in Claude Code. The agent does the same
engineering work and explains it for a beginner engineer or a non-engineer:
every change ends with what changed, why, and what to look at next; a merge,
a template update or a failure gets a report of what shows it and what is
still unknown; every decision comes with one recommended option. The text is
in [`.claude/output-styles/`](.claude/output-styles/).

To turn it off for yourself, type `/output-style default` in Claude Code. It
writes this to `.claude/settings.local.json`, which is yours alone and never
committed; writing it by hand does the same from the next session:

```json
{
  "outputStyle": "default"
}
```

Delete that line to have the style again.

A choice in your own `~/.claude/settings.json` does not turn it off: the
project's setting takes precedence over it.

`skillListingBudgetFraction` gives the list of skills the agent can pick from
1.5% of the model's context instead of 1%. On a model with 200k tokens of
context, 1% shortened some skill descriptions to about their name, so the
agent could not tell when to use them; at 1.5% none were shortened, and the
list grew by about 200 tokens in every session. On a 1M model nothing
changed.

## Contributing

[`CONTRIBUTING.md`](CONTRIBUTING.md), in particular the test policy. `main` is
protected; a change lands as a pull request with green checks.

## License

[Apache-2.0](LICENSE).

## About this repository

Created from [`coolbress/plinth-template`](https://github.com/coolbress/plinth-template).
The CI checks come from [`coolbress/plinth`](https://github.com/coolbress/plinth).

## First day

- If the merge stays blocked on CodeQL, push once more: `git commit --allow-empty -m 'ci: trigger code scanning' && git push`.
- If your everyday gh token is fine-grained with selected repositories, add `nexusbt` to it: https://github.com/settings/personal-access-tokens
- Dependabot opens pull requests from the first minute: merge one when every required check is green, or close it. CodeQL does not analyse a head Dependabot pushed; `ci / deps` and the tests run on it, and `main` is analysed after the merge. Its first one usually lands while the door waits for CodeQL, so the door's own pull request is #2. After "Update branch" the merge stays blocked for a minute or two while the required checks and CodeQL run on the new head, and a merge tried then is refused with "the base branch policy prohibits the merge": wait for the state to read clean rather than adding an approval, which a person's own branch update did not need.

Made with [plinth](https://github.com/coolbress/plinth).
