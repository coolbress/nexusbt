"""`nexusbt backtest FILE[:VAR]` (3.10; T3.13c, #919 Decisions 21, 42, 43 and 44): the strategy a
file holds, the flags, the command kept in the run's `source/`, and what stops by name."""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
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
def project(package: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A working folder naming the package; `sys.path` is put back after a test."""
    toml = f'{_FAMILY}[data]\npath = "{package.as_posix()}"\npins = "index"\n'
    (tmp_path / "nexusbt.toml").write_text(toml, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    return tmp_path


def write(project: Path, *names: str) -> None:
    text = "".join(_STRATEGY.format(name=n) for n in names) or "x = 1\n"
    (project / "mine.py").write_text(text, encoding="utf-8")


def last_id(out: str) -> str:
    """The run id: the second word of the last line, `run {id}` (#920 Decision 4)."""
    return out.strip().splitlines()[-1].split()[1]


def kept(project: Path, line: str) -> dict[str, Any]:
    text = (project / "runs" / last_id(line) / "source/command.json").read_text("utf-8")
    return dict(json.loads(text))


def test_the_command_line_runs_a_strategy_file_and_keeps_its_command(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(project, "momentum")
    sets = ["--set", "n=3", "--set", "defaults.capital=5e6"]
    assert main(["backtest", "mine.py", *_WEEK, *sets]) == 0
    out = capsys.readouterr().out
    assert re.fullmatch(r"run \S+", out.strip().splitlines()[-1])  # #920 Decision 4: last line
    assert out.startswith("mine · ")  # and the first screen before it
    folder = project / "runs" / last_id(out)
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    assert (manifest["source"]["entry"], manifest["params"]) == ("mine.py", {"n": 3})
    assert manifest["config"]["defaults.capital"] == {"value": 5000000.0, "place": "CLI"}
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
    sets = ["n=3", "defaults.capital=5000000", "execution.at=open", "a=3 # x", "b=1,2"]
    _command.backtest("mine.py", segment="train", start="2019-02-01", end="2020-03-31",
                      preset="zipline", no_scenarios=True, sets=sets)  # fmt: skip
    assert seen["given"] == {"defaults": {"start": "2019-02-01", "end": "2020-03-31",
                                          "preset": "zipline"},
                             "split": {"default_segment": "train"}}  # fmt: skip
    assert seen["params"] == {"n": 3, "a": "3 # x", "b": "1,2"}  # not 3, not 1
    assert seen["also"] == {"defaults": {"capital": 5000000}, "execution": {"at": "open"}}
    assert sorted(seen["command"]) == ["end", "no_scenarios", "preset", "segment", "set", "start",
                                       "var"]  # fmt: skip


@pytest.mark.parametrize(
    "flag",
    ["--scenarios a", "--offsets 3", "--preview", "--method cpcv", "--method-opt k=1",
     "--grid n=2,3", "--save-detail"],
)  # fmt: skip
def test_the_flags_not_built_yet_stop_by_name(project: Path, flag: str) -> None:
    write(project, "momentum")
    with pytest.raises(NotImplementedError, match=f"backtest {flag.split()[0]}: not built yet"):
        main(["backtest", "mine.py", *flag.split()])
    assert not (project / "runs").exists()


def test_full_prints_the_details_between_the_headline_and_the_run_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#920 Decision 4 and 3.9: the screen, with `--full` the details after it, `run {id}` last;
    without `--full` the details are not printed."""
    write(project, "momentum")
    assert main(["backtest", "mine.py", *_WEEK]) == 0
    plain = capsys.readouterr().out
    assert main(["backtest", "mine.py", *_WEEK, "--full"]) == 0
    full = capsys.readouterr().out
    assert "assumptions " not in plain
    assert plain.splitlines()[0] == full.splitlines()[0]
    head, _, rest = full.partition("details   run.details() · nexusbt backtest … --full\n")
    assert head.startswith("mine · ")
    body, tail = rest.strip().rsplit("\n", 1)
    assert re.fullmatch(r"run \S+", tail)
    assert body.startswith("\nmine   run ") or body.startswith("mine   run ")
    assert "assumptions " in body
    assert re.search(r"lines not built (\d+)", head)  # the count already holds the details


def test_a_file_outside_the_working_folder_is_the_entry_not_an_outside_module(
    project: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    far = tmp_path_factory.mktemp("far") / "far.py"
    far.write_text(_STRATEGY.format(name="momentum"), encoding="utf-8")
    assert main(["backtest", str(far), *_WEEK]) == 0
    folder = project / "runs" / last_id(capsys.readouterr().out)
    source = json.loads((folder / "manifest.json").read_text("utf-8"))["source"]
    assert source["entry"] == "_entry/far.py"
    assert "_nexusbt_file_far" not in source["outside"]  # pytest's own modules are in it


def test_a_run_from_the_command_line_is_rerun_with_identical_outputs(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(project, "momentum")
    args = ["backtest", "mine.py:momentum", *_WEEK, "--set", "n=3", "--no-scenarios"]
    (project / "go.py").write_text(f"from nexusbt.cli.main import main\nmain({args!r})\n", "utf-8")
    made = subprocess.run([sys.executable, "go.py"], capture_output=True, text=True, check=True)
    run_id = last_id(made.stdout)  # a process of its own, as the command is
    assert main(["rerun", run_id]) == 0
    first, second = capsys.readouterr().out.strip().split("\n")  # 3.10: `run {new} from {old}`
    assert first.endswith(f"from {run_id}")
    assert second == "outputs identical (value, physical)"
    new = first.split()[1]
    assert kept(project, f"run {new}") == kept(project, f"run {run_id}")  # the command, again


def test_rerun_of_a_command_run_without_its_command_stops_and_runs_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(project, "momentum")
    assert main(["backtest", "mine.py", *_WEEK]) == 0
    run_id = last_id(capsys.readouterr().out)
    source = project / "runs" / run_id / "source"
    source.chmod(0o755)  # a sealed run is read-only
    (source / "command.json").unlink()
    assert main(["rerun", run_id]) == 1
    err = capsys.readouterr().err
    assert err.startswith("ReplayError [E15]")
    assert (
        f"run {run_id} was made by `nexusbt backtest`, and source/command.json is not in it" in err
    )
    assert [p.name for p in (project / "runs").iterdir() if p.is_dir()] == [run_id]


_AT_LOAD = [
    'nx.backtest(strategy, start="2019-01-07", end="2019-01-11")',
    "nx.screen(None)",
    'nx.run_pipeline(None, start="2019-01-07", end="2019-01-11", save=True)',
]


@pytest.mark.parametrize("call", _AT_LOAD)
def test_a_file_that_saves_a_run_while_it_loads_is_e16_and_saves_nothing(
    project: Path, package: Path, capsys: pytest.CaptureFixture[str], call: str
) -> None:
    (project / "script.py").write_text(_STRATEGY.format(name="strategy") + call + "\n", "utf-8")
    before = sorted(package.rglob("*"))
    assert main(["backtest", "script.py", *_WEEK]) == 1
    err = capsys.readouterr().err
    assert err.startswith("ConfigError [E16]")
    assert "script.py calls " in err
    assert (
        'put the call under `if __name__ == "__main__":`, or run it with `python script.py`' in err
    )
    assert not (project / "runs").exists()  # no run folder, no index row
    assert sorted(package.rglob("*")) == before  # no pin


@pytest.mark.parametrize(
    "tail",
    ['if __name__ == "__main__":\n    nx.backtest(strategy)',
     'nx.run_pipeline(nx.Pipeline({"c": nx.Price.close.latest}), start="2019-01-07",'
     ' end="2019-01-11")'],
)  # fmt: skip
def test_a_guarded_call_or_one_that_saves_nothing_leaves_the_command_one_run(
    project: Path, capsys: pytest.CaptureFixture[str], tail: str
) -> None:
    (project / "script.py").write_text(_STRATEGY.format(name="strategy") + tail + "\n", "utf-8")
    assert main(["backtest", "script.py", *_WEEK]) == 0
    assert len([p for p in (project / "runs").iterdir() if p.is_dir()]) == 1
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("run ")
