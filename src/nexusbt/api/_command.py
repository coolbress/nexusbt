"""`nexusbt backtest FILE[:VAR]` (3.10; #919 Decisions 21, 42, 43 and 44): the Strategy a file
holds, the flags as the command line's place (3.11), and the command kept as data in the run's
`source/command.json`. The file is the run's entry file, the person's own."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from nexusbt.api import Run, _rerun
from nexusbt.api._strategy import Strategy
from nexusbt.config import _presets
from nexusbt.config._places import Place
from nexusbt.contracts import ConfigError


def _refuse(what: str, argument: str, why: str, fix: str) -> ConfigError:
    return ConfigError(what=what, where=argument, why=why, fix=fix, more="spec 3.10",
                       layer=f"config — {argument}")  # fmt: skip


def split(target: str) -> tuple[Path, str | None]:
    """`FILE[:VAR]`: a name after the last colon is the variable (`C:\\x.py` has none)."""
    head, colon, var = target.rpartition(":")
    return (Path(head), var) if colon and head and var.isidentifier() else (Path(target), None)


def _load(file: Path) -> Any:
    """The file as a module, its folder on the path as `python FILE` leaves it, in `sys.modules`
    (where the source capture and the probes look, 5.9.3) under a name no other module has."""
    spec = importlib.util.spec_from_file_location(f"_nexusbt_file_{file.stem}", file)
    if not file.is_file() or spec is None or spec.loader is None:
        raise _refuse(f"{file} is not a Python file", f"argument {file}",
                      "the command runs the Strategy that a Python file holds (3.10)",
                      "give the path of a .py file, as `nexusbt backtest mine.py`")  # fmt: skip
    sys.path.insert(0, str(file.resolve().parent))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    _rerun.LOADING = file  # a call of the file that saves a run is E16 (Decision 45)
    try:
        spec.loader.exec_module(module)
    finally:
        _rerun.LOADING = None
    return module


def _pick(module: Any, file: Path, var: str | None) -> tuple[str, Strategy]:
    """Decision 42: `VAR`; else `strategy`; else the file's one Strategy; else E16."""
    found = {n: v for n, v in vars(module).items() if isinstance(v, Strategy)}
    names = ", ".join(found) or "none"
    if var is not None:
        if var not in vars(module):
            raise _refuse(f"{file.name} has no variable {var}", f"argument {file.name}:{var}",
                          "FILE:VAR names a variable of the file",
                          f"its strategies: {names}")  # fmt: skip
        if not isinstance(vars(module)[var], Strategy):
            raise NotImplementedError(f"backtest of a {type(vars(module)[var]).__name__}")
        return var, found[var]
    if "strategy" in found:
        return "strategy", found["strategy"]
    if len(found) == 1:
        return next(iter(found.items()))
    if not found:
        raise _refuse(f"{file.name} has no Strategy", f"argument {file.name}",
                      "the command runs the Strategy that a file holds (3.10)",
                      "define one, as `strategy = nx.Strategy(...)`")  # fmt: skip
    raise _refuse(f"{file.name} has {len(found)} strategies and none is named strategy: {names}",
                  f"argument {file.name}",
                  "without :VAR the command runs `strategy`, or the file's one Strategy (3.10)",
                  f"name one, as {file.name}:{next(iter(found))}")  # fmt: skip


def _value(text: str) -> Any:
    """`--set`'s value: TOML where it parses (a date as its ISO text), else the string. Read as
    an array's one item, `3 # x` and `1,2` are strings, not 3 and 1."""
    try:
        (value,) = tomllib.loads(f"v = [{text}]")["v"]
    except ValueError:  # a TOML error, or not one item
        return text
    return value.isoformat() if type(value) is dt.date else value


def _sets(items: Sequence[str]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """`--set k=v` (Decision 21): a dotted key is a setting, an undotted one a parameter."""
    settings: dict[str, dict[str, Any]] = {}
    params: dict[str, Any] = {}
    for item in items:
        key, equals, text = item.partition("=")
        if not equals or not key:
            raise _refuse(f"--set {item} is not k=v", f"argument --set {item}",
                          "--set takes a key and its value", "write it as --set n=20")  # fmt: skip
        table, dot, name = key.partition(".")
        held = settings.setdefault(table, {}) if dot else params
        held_key, value = (name if dot else key), _value(text)
        if held_key in held and held[held_key] != value:
            raise _refuse(f"--set {key} is given twice, as {held[held_key]!r} and {value!r}",
                          f"argument --set {key}", "one key has one value at a place (3.11)",
                          "give it once")  # fmt: skip
        held[held_key] = value
    return settings, params


def scenarios_beside_preset(preset: str | None, sets: Sequence[str]) -> None:
    """E16 for `--scenarios` where the command line names the `zipline` preset, as `--preset`
    or by `--set` (#923 Decision 8)."""
    # `--set` is only looked through: what is wrong in it is said as before, after this
    set_to = (_value(v) for k, _, v in (s.partition("=") for s in sets) if k == "defaults.preset")
    if preset == "zipline" or "zipline" in set_to:
        _presets.refuse_scenarios("--scenarios")


def backtest(
    target: str,
    *,
    sets: Sequence[str] = (),
    segment: str | None = None,
    start: str | None = None,
    end: str | None = None,
    preset: str | None = None,
    no_scenarios: bool = False,
) -> Run:
    """Run `target`'s strategy; `source/command.json` keeps the variable and the flags given."""
    from nexusbt.api._run import run_backtest  # the loop and `compute`: only a run needs them

    path, var = split(target)
    module = _load(path)
    chosen, strategy = _pick(module, path, var)
    settings, params = _sets(sets)
    given: dict[str, dict[str, Any]] = {  # None is not given, in every place (3.11)
        "defaults": {"start": start, "end": end,
                     "preset": None if preset == "realistic" else preset},  # chooses none (8)
        "split": {"default_segment": segment},
    }  # fmt: skip
    flags = {"segment": segment, "start": start, "end": end, "preset": preset,
             "no_scenarios": no_scenarios or None, "set": list(sets) or None}  # fmt: skip
    command: Mapping[str, Any] = {"var": chosen, **{k: v for k, v in flags.items() if v}}
    return run_backtest(strategy, given, params, place=Place.CLI, also=settings or None,
                        entry=path.resolve(), command=command)  # fmt: skip


def again(file: Path, saved: Mapping[str, Any]) -> Run:
    """`rerun` of a run made by the command: `saved`, its `command.json`, called again on its
    kept `file` (Decision 44)."""
    return backtest(f"{file}:{saved['var']}", sets=saved.get("set", ()),
                    no_scenarios=saved.get("no_scenarios", False),
                    **{k: saved.get(k) for k in ("segment", "start", "end", "preset")})  # fmt: skip
