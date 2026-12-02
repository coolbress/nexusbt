"""`nexusbt backtest FILE[:VAR]` (3.10; T3.13c, #919 Decisions 21, 42, 43 and 44): the strategy a
file holds, the flags, the command kept in the run's `source/`, and what stops by name."""

from __future__ import annotations

import datetime as dt
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nexusbt.api import _command
from nexusbt.cli.main import main
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit

_FAMILY = '[research]\nfamily_id = "00000000-0000-4000-8000-000000000000"\n'
_STRATEGY = """\
import nexusbt as nx
{name} = nx.Strategy(universe=nx.universe("KR"), signal=nx.Price.close.latest,
                     rebalance=nx.daily(), portfolio=nx.top(nx.param(2, name="n")))
"""
_WEEK = ["--start", "2019-01-07", "--end", "2019-01-11"]


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_snapshot(
        tmp_path_factory.mktemp("cli") / "data", preset="small", markets=("KR",), n_kr=4,
        start=dt.date(2019, 1, 1), end=dt.date(2019, 3, 29),
    )  # fmt: skip


@pytest.fixture
def project(package: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A working folder naming the package; the modules a test loads are taken out again."""
    toml = f'{_FAMILY}[data]\npath = "{package.as_posix()}"\npins = "index"\n'
    (tmp_path / "nexusbt.toml").write_text(toml, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    path = list(sys.path)
    yield tmp_path
    sys.path[:] = path
    for name, module in list(sys.modules.items()):
        if str(getattr(module, "__file__", None) or "").startswith(str(tmp_path.resolve())):
            del sys.modules[name]


def write(project: Path, *names: str) -> None:
    text = "".join(_STRATEGY.format(name=n) for n in names) or "x = 1\n"
    (project / "mine.py").write_text(text, encoding="utf-8")


def kept(project: Path, line: str) -> dict[str, Any]:
    text = (project / "runs" / line.split()[1] / "source/command.json").read_text("utf-8")
    return dict(json.loads(text))


def test_the_command_line_runs_a_strategy_file_and_keeps_its_command(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(project, "momentum")
    sets = ["--set", "n=3", "--set", "defaults.capital=5e6"]
    assert main(["backtest", "mine.py", *_WEEK, *sets]) == 0
    out = capsys.readouterr().out
    assert (out.count("\n"), out.startswith("run ")) == (1, True)  # Decision 21: the one line
    folder = project / "runs" / out.split()[1]
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    assert (manifest["source"]["entry"], manifest["params"]) == ("mine.py", {"n": 3})
    assert manifest["config"]["defaults.capital"] == {"value": 5000000.0, "place": "CLI"}
    assert manifest["config"]["defaults.start"] == {"value": "2019-01-07", "place": "CLI"}
    assert (folder / "source" / "mine.py").is_file()
    assert kept(project, out) == {
        "end": "2019-01-11", "set": ["n=3", "defaults.capital=5e6"], "start": "2019-01-07",
        "var": "momentum",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("names", "target", "ran"),
    [(("strategy",), "mine.py", "strategy"), (("other", "strategy"), "mine.py", "strategy"),
     (("momentum",), "mine.py", "momentum"), (("a", "b"), "mine.py:b", "b")],
)  # fmt: skip
def test_the_strategy_a_file_runs(
    project: Path, capsys: pytest.CaptureFixture[str], names: tuple[str, ...], target: str, ran: str
) -> None:
    write(project, *names)
    assert main(["backtest", target, *_WEEK]) == 0
    assert kept(project, capsys.readouterr().out)["var"] == ran


@pytest.mark.parametrize(
    ("names", "args", "said"),
    [(("a", "b"), ["mine.py"], "mine.py has 2 strategies and none is named strategy: a, b"),
     ((), ["mine.py"], "mine.py has no Strategy"),
     (("momentum",), ["mine.py:other"], "mine.py has no variable other"),
     (("momentum",), ["gone.py"], "gone.py is not a Python file"),
     (("momentum",), ["mine.py", "--set", "n=3", "--set", "n=4"], "--set n is given twice"),
     (("momentum",), ["mine.py", "--start", "2019-01-07", "--set", "defaults.start=2019-01-08"],
      "[defaults] start is given twice"),
     (("momentum",), ["mine.py", "--set", "n"], "--set n is not k=v")],
)  # fmt: skip
def test_what_the_command_line_refuses_is_e16(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    names: tuple[str, ...],
    args: list[str],
    said: str,
) -> None:
    write(project, *names)
    assert main(["backtest", *args]) == 1
    err = capsys.readouterr().err
    assert err.startswith("ConfigError [E16]")
    assert said in err
    assert not (project / "runs").exists()  # a refusal records nothing


def test_the_flags_reach_the_arguments_that_backtest_takes(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(project, "momentum")
    seen: dict[str, Any] = {}

    def spy(strategy: Any, given: Any, params: Any, **how: Any) -> str:
        seen.update(given=given, params=params, **how)
        return "spied"

    monkeypatch.setattr("nexusbt.api._run.run_backtest", spy)
    sets = ["n=3", "defaults.capital=5000000", "execution.at=open"]
    got = _command.backtest("mine.py", segment="train", start="2019-02-01", end="2020-03-31",
                            preset="zipline", no_scenarios=True, sets=sets)  # fmt: skip
    assert str(got) == "spied"
    assert seen["given"] == {"defaults": {"start": "2019-02-01", "end": "2020-03-31",
                                          "preset": "zipline"},
                             "split": {"default_segment": "train"}}  # fmt: skip
    assert (seen["params"], seen["also"]) == (
        {"n": 3}, {"defaults": {"capital": 5000000}, "execution": {"at": "open"}})  # fmt: skip
    assert seen["command"] == {
        "var": "momentum", "segment": "train", "start": "2019-02-01", "end": "2020-03-31",
        "preset": "zipline", "no_scenarios": True, "set": sets,
    }  # fmt: skip


@pytest.mark.parametrize(
    "flag",
    ["--scenarios a", "--offsets 3", "--preview", "--method cpcv", "--method-opt k=1",
     "--grid n=2,3", "--save-detail", "--full"],
)  # fmt: skip
def test_the_flags_not_built_yet_stop_by_name(project: Path, flag: str) -> None:
    write(project, "momentum")
    with pytest.raises(NotImplementedError, match=f"backtest {flag.split()[0]}: not built yet"):
        main(["backtest", "mine.py", *flag.split()])
    assert not (project / "runs").exists()


def test_rerun_of_a_run_from_the_command_line_runs_nothing_yet(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(project, "momentum")
    assert main(["backtest", "mine.py", *_WEEK]) == 0
    run_id = capsys.readouterr().out.split()[1]
    before = sorted(p.name for p in (project / "runs").iterdir())
    with pytest.raises(NotImplementedError, match="made by `nexusbt backtest`: not built yet"):
        main(["rerun", run_id])
    assert sorted(p.name for p in (project / "runs").iterdir()) == before
