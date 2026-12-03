"""`nx.rerun` (3.8, 5.9.3, 5.9.4; T1.15, #250).

The run's `source/` runs again in a new Python process with `source/` first on `sys.path`, so
the captured helpers come before same-named files of the working folder. Inside that process
`ACTIVE` names the run reproduced: the snapshot opens with each file's sha256 and must have the
recorded semantic hash, the config is `source/nexusbt.toml`, and the run sealed is indexed as
`run_kind = rerun` with `derived_from`. A 6.6 error crosses back to the caller as its class.

A project module outside the project folder (an editable install, 6.5 (6), #577) is not kept in
`source/`: the run records its name and its file's sha256 (5.9.2 `source.outside`), and a rerun
whose module now hashes otherwise, or is gone, is E15 naming the module (#250 Decisions).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import runpy
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from nexusbt import contracts
from nexusbt.api._pipeline import COUNT_KEYS, KEYS
from nexusbt.contracts import FOLDER, LOCAL, ConfigError, NexusBTError, ReplayError, SnapshotError
from nexusbt.data import CapabilityRequest, DataConfig, _package, open_snapshot

if TYPE_CHECKING:
    from nexusbt.data import Snapshot


@dataclass(slots=True)
class Replay:
    run_id: str
    source: Path
    manifest: dict[str, Any]
    new_snapshot: bool
    sealed: list[str] = field(default_factory=list)


ACTIVE: Replay | None = None  # set only inside a rerun's new process
_H6 = re.compile(r"-([0-9a-f]{6})(?:-\d+)?$")  # 5.9.1: `…-<h6>`, or `-2`, `-3` after it
#: The new process: `-c`, so this module is imported once, as `api` reads it.
_CHILD = ("import sys; from pathlib import Path; from nexusbt.api import _rerun; a = sys.argv; "
          "sys.exit(_rerun.child(Path(a[1]), Path(a[2]), a[3:] == ['new']))")  # fmt: skip


def read(folder: Path) -> dict[str, Any]:
    return dict(json.loads((folder / "manifest.json").read_text(encoding="utf-8")))


def config_file() -> Path | None:
    return found if ACTIVE and (found := ACTIVE.source / "nexusbt.toml").is_file() else None


def project() -> Path:
    return ACTIVE.source if ACTIVE else Path.cwd().resolve()


def index_columns(kind: str, h6: str) -> dict[str, str]:
    """5.9.5: the run of the reproduced run's kind and inputs (h6) is `run_kind = rerun`; it,
    or with `new_snapshot` a run of that kind, names its origin. Other runs the entry file
    saves are plain runs."""
    if ACTIVE is None or kind != ACTIVE.manifest["kind"]:
        return {}
    if ACTIVE.new_snapshot:
        return {"derived_from": ACTIVE.run_id}
    same = (m := _H6.search(ACTIVE.run_id)) is not None and m[1] == h6
    return {"run_kind": "rerun", "derived_from": ACTIVE.run_id} if same else {}


def sealed(run_id: str) -> None:
    if ACTIVE is not None:
        ACTIVE.sealed.append(run_id)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


#: The entry file's own names: `__mp_main__` is the one `import multiprocessing` gives it. The
#: entry is kept in `source/` (5.9.3), so neither is an outside module (#644 Decisions).
_ENTRY_NAMES = ("__main__", "__mp_main__")

#: The file `nexusbt backtest` is loading, while it loads (#919, 45).
LOADING: Path | None = None


def _saved(folder: Path) -> Path:
    """`source/command.json` of a run, which a run of `nexusbt backtest` keeps (#919, 44)."""
    return folder / "source" / "command.json"


def refuse_while_loading(call: str) -> None:
    """E16 for `call`, which would save a run, made while `nexusbt backtest` loads its file:
    that run's entry file would be the `nexusbt` program, so it could not be rerun (#919, 45)."""
    if LOADING is not None:
        name = LOADING.name
        raise ConfigError(
            what=f"{name} calls {call} while `nexusbt backtest` loads it", where=f"file {name}",
            why="the call would save a run of its own, which `rerun` could not run again",
            fix=f'put the call under `if __name__ == "__main__":`, or run it with `python {name}`',
            more="spec 3.10", layer=f"your code — file {name}",
        )  # fmt: skip


def outside(modules: Mapping[str, Path], project: Path) -> dict[str, str]:
    """5.9.2 `source.outside`: module name → sha256 of each project module whose file is
    outside `project`, so not in `source/`; a name, never a path (5.9.3 "No local path")."""
    return {name: _sha256(path) for name, path in modules.items()
            if name not in _ENTRY_NAMES and path.is_file()
            and not path.resolve().is_relative_to(project)}  # fmt: skip


def _check_outside(replay: Replay) -> None:
    """Each recorded outside module, found as the new process imports it, must hash the same.
    A run saved before #644's fix may record `__mp_main__`, its entry file: not checked."""
    for name, digest in replay.manifest["source"].get("outside", {}).items():
        if name in _ENTRY_NAMES:
            continue
        failed = False
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            spec = None
        except Exception:  # finding a submodule imports its package, whose changed code may raise
            spec, failed = None, True
        file = Path(spec.origin) if spec and spec.origin else None
        if spec is None and not failed:
            raise _not_found(name, replay.run_id)
        if failed:
            how = "changed"
        elif file is None or not file.is_file():
            how = "is missing"  # the name resolves, but no file is where it points
        elif _sha256(file) != digest:
            how = "changed"
        else:
            continue
        raise ReplayError(
            what=f"helper module {name} {how} since run {replay.run_id} and is not kept in "
                 "source/: it is outside the project folder",
            where=f"module {name}", why="a rerun needs the exact code it ran",
            fix=f"restore {name} as it was at the run", more="spec 5.9.2 source.outside",
            subject=f"run {replay.run_id}", layer=f"data — run {replay.run_id} / source",
        )  # fmt: skip


def _not_found(name: str, run_id: str) -> ReplayError:
    """#644 Decisions: a recorded name no finder resolves in the new process (a module loaded
    from a path, an alias, one beside an entry outside the project) is not shown to be the
    same code; it is not shown to be gone either, so nothing is to be restored."""
    return ReplayError(
        what=f"helper module {name} cannot be found by its name from the rerun's process; it was "
             f"outside the project folder at run {run_id}, so only its name and sha256 are kept",
        where=f"module {name}", why="a rerun needs the exact code it ran",
        fix=f"make {name} importable by its name (install it, or put its folder on sys.path), or "
            "keep it inside the project folder, where the run keeps the file",
        more="spec 5.9.2 source.outside", subject=f"run {run_id}",
        layer=f"data — run {run_id} / source",
    )  # fmt: skip


def check_snapshot(opened: Snapshot) -> None:
    """3.8: a rerun reads the data it ran on, confirmed by the semantic hash (E15)."""
    recorded = ACTIVE.manifest.get("snapshot_semantic_hash") if ACTIVE else None
    if ACTIVE and not ACTIVE.new_snapshot and opened.semantic_hash != recorded:
        raise unavailable(ACTIVE.run_id, ACTIVE.manifest, "it has another semantic hash")


def _has_manifest(path: Path) -> bool:
    try:
        return (_package(path) / "tds.json").is_file()
    except (OSError, ValueError):  # `LATEST` unreadable, or naming a folder outside
        return False


def not_opened(error: SnapshotError, path: Path | None = None) -> None:
    """#636 Decisions: on an exact rerun, an E14 about the run's recorded snapshot is E15: its
    layer names that snapshot, or `path`, the package that did not open, has no `tds.json` to
    show it is another (the package moved). Any other E14, and each with `new_snapshot` (a new
    run, 3.8), stays the snapshot's own error."""
    if ACTIVE is None or ACTIVE.new_snapshot:
        return
    recorded = ACTIVE.manifest.get("snapshot_id", "-")
    named = error.layer.startswith(f"data — snapshot {recorded} /")
    if not named and (path is None or _has_manifest(path)):
        return  # another snapshot, or an error raised with no package to look at
    why = "it does not open or its files differ from tds.json (semantic·physical mismatch)"
    raise unavailable(ACTIVE.run_id, ACTIVE.manifest, why) from error


def open_data(
    cfg: DataConfig, *, sha256: bool = False, required: CapabilityRequest | None = None
) -> Snapshot:
    """`open_snapshot`, its E14 E15 on an exact rerun of that snapshot (`not_opened`)."""
    try:
        return open_snapshot(cfg, sha256=sha256, required=required)
    except SnapshotError as unread:  # the package moved, or a file's bytes differ
        not_opened(unread, Path(cfg.path))
        raise


def unavailable(run_id: str, manifest: Mapping[str, Any], why: str) -> ReplayError:
    snapshot = manifest.get("snapshot_id", "-")
    return ReplayError(
        what=f"snapshot {snapshot} is not available: {why}", where=f"run {run_id}",
        why="a rerun needs the exact data it ran on", subject=f"run {run_id}",
        fix="nx.rerun(id, new_snapshot=True) creates a new run",
        more="nx.runs(); tds check snap --level full",
        layer=f"data — snapshot {snapshot} / tds.json / column - / producer -",
    )  # fmt: skip


def child(folder: Path, out: Path, new_snapshot: bool) -> int:
    """The new process: run `folder`'s entry file from its `source/`; write what it sealed."""
    global ACTIVE
    ACTIVE = replay = Replay(folder.name, folder / "source", read(folder), new_snapshot)
    sys.argv = [str(entry := replay.source / replay.manifest["source"]["entry"])]
    # 5.9.3 (1): captured helpers first: the entry's folder, as `python <entry>` puts it, then
    # `source/` and its copy of each import folder inside the project (a `src/` layout)
    here = Path.cwd().resolve()
    found = [Path(p).resolve() for p in sys.path if Path(p).is_absolute()]
    kept = [replay.source / p.relative_to(here) for p in found if p.is_relative_to(here)]
    sys.path[:0] = [str(entry.parent), str(replay.source), *map(str, kept)]
    try:
        if not new_snapshot:  # a new run is not a reproduction: its code is today's (3.8)
            _check_outside(replay)
        try:
            if _saved(
                folder
            ).is_file():  # made by `nexusbt backtest`: its command, again (#919, 44)
                from nexusbt.api import _command

                _command.again(entry, json.loads(_saved(folder).read_text(encoding="utf-8")))
            else:
                runpy.run_path(str(entry), run_name="__main__")
        except SnapshotError as unread:  # E15 when it is about the run's snapshot (#636)
            not_opened(unread)
            raise
    except NexusBTError as error:
        fields = {"at": error.at, "subject": error.subject, "layer": error.layer, **error.parts}
        out.write_text(json.dumps({"error": {"code": error.code, **fields}}), encoding="utf-8")
        return 1
    out.write_text(json.dumps({"sealed": replay.sealed}), encoding="utf-8")
    return 0


def _error(found: dict[str, Any]) -> NexusBTError:
    code, named = found.pop("code"), vars(contracts).values()
    errors = [c for c in named if isinstance(c, type) and issubclass(c, NexusBTError)]
    return next((c for c in errors if c.code == code), NexusBTError)(**found)


def _unrecorded(old: Mapping[str, Any], new_snapshot: bool) -> str:
    """The note after outputs that differ (#250, #815 Decisions): a manifest saved before
    `source.outside` is "not recorded", never `{}`, so its outside helpers were not checked;
    a new run's (`new_snapshot`, 3.8) difference is expected and takes no note."""
    unrecorded = not new_snapshot and "outside" not in old.get("source", {})
    return "; this run's outside helpers were not recorded" if unrecorded else ""


def compare(old: Mapping[str, Any], new: Mapping[str, Any], *, new_snapshot: bool) -> str:
    """5.9.4: each table of the reproduced run against the new run's, by value and bytes."""
    tables = {k: v for k, v in old["outputs"].items() if not k.startswith("source/")}
    kinds = [h for h in ("value", "physical") if any(f"{h}_sha256" in v for v in tables.values())]
    differ = [f"{name} (only in the new run)" for name in _only_new(old, new)]  # #867
    for name, hashes in tables.items():
        got = new["outputs"].get(name, {})
        if which := [h for h in kinds if hashes.get(f"{h}_sha256") != got.get(f"{h}_sha256")]:
            differ.append(f"{name} ({', '.join(which)})")
    differ.sort()
    if not differ:
        return f"outputs identical ({', '.join(kinds)})"
    return "outputs differ: " + "; ".join(differ) + _unrecorded(old, new_snapshot)


#: #637 Decisions: a run without NAV is compared within L1-a's tolerance (8.1) when the
#: environment differs: `|a - b| <= ABS_TOL + REL_TOL·|b|`, cell by cell on the same keys.
ABS_TOL = REL_TOL = 1e-9
_TOLERANCE = f"|a{chr(0x2212)}b| ≤ 1e-9 + 1e-9·|b|"  # 8.1's minus sign (U+2212), as approved
#: The key each table's rows are matched on: the one its value hash orders rows by (5.9.2).
_KEYS = {"pipeline.parquet": KEYS, "term_diagnostics.parquet": COUNT_KEYS}


def _lock_sha256(path: Path) -> str | None:
    return _sha256(path) if path.is_file() else None


#: #867 (the owner, 2026-11-28): the fields of the manifest's `environment` (5.9.2) whose
#: difference is another environment. `machine_id` names the host, not what computes, and
#: `uv_lock_sha256` is the engine lock, compared as `uv.lock` with the project's.
_FIELDS = ("python", "platform", "cpu", "packages", "numerics")


def _only_new(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """#867: the outputs the new run wrote that the saved manifest does not name."""
    kept = old["outputs"]
    return sorted(k for k in new["outputs"] if not k.startswith("source/") and k not in kept)


def environment_differs(folder: Path, project: Path, now: Mapping[str, Any]) -> list[str]:
    """What makes the new run's environment another one, empty when it is the same.

    `uv.lock` when the captured engine or project lock differs from the current one by sha256,
    a project lock on one side only included (#637 Decisions 1); then each field of `_FIELDS`
    the saved `environment` holds with another value than `now`, the new run's (#867): a lock
    is the same on every platform. `now` is what the new process sealed after running the same
    entry file, so a thread variable or a path that file sets is on both sides. A field an
    older manifest does not hold is not judged.
    """
    from nexusbt.artifacts._runstore import _engine_lock  # as a saved run reads it (5.9.3)

    kept = folder / "source"
    fields = []
    if (_lock_sha256(kept / "engine-uv.lock") != hashlib.sha256(_engine_lock()).hexdigest()
            or _lock_sha256(kept / "uv.lock") != _lock_sha256(project / "uv.lock")):  # fmt: skip
        fields.append("uv.lock")
    saved = read(folder).get("environment") or {}
    return fields + [name for name in _FIELDS if name in saved and not _same(name, saved, now)]


#: The names `packages` writes in place of a distribution's own (5.9.3).
_MASKS = (LOCAL, FOLDER)


def _same(name: str, saved: Mapping[str, Any], now: Mapping[str, Any]) -> bool:
    """Whether the field `name` is the same in both. `packages` is masked by the names of the
    machine and user that sealed it (#1003 Decisions 2 to 4) and of the folder it was sealed in
    (Decision 1), so a distribution one side writes as `"<local path>"` or `"<folder name>"` is
    the one the other side alone names at that version: the same run on another user's account,
    or after the project folder is renamed (#1029), is not another environment by the masking
    alone."""
    one, other = saved.get(name), now.get(name)
    if name != "packages" or not isinstance(one, dict) or not isinstance(other, dict):
        return bool(one == other)
    hid = [Counter(v for k in _MASKS for v in _versions(p.get(k))) for p in (one, other)]
    hid = [hid[0] - hid[1], hid[1] - hid[0]]  # what both sides hide is the same
    named = [{k: v for k, v in p.items() if k not in _MASKS} for p in (one, other)]
    both = named[0].keys() & named[1].keys()
    alone = [Counter(v for k, v in n.items() if k not in both) for n in named]
    return all(named[0][k] == named[1][k] for k in both) and alone == [hid[1], hid[0]]


def _versions(hidden: object) -> list[str]:
    """The versions a masked entry of `packages` keeps, joined by ", " where it is several."""
    return hidden.split(", ") if isinstance(hidden, str) else []


def _beyond(old: pa.Table, new: pa.Table, keys: Sequence[str]) -> bool:
    """Whether `new` differs from `old` beyond the tolerance: the same columns and keys, each
    float cell within it (NaN agreeing with NaN, null with null), every other cell equal."""
    if not old.schema.equals(new.schema) or old.num_rows != new.num_rows:  # names and types
        return True
    order = [(k, "ascending") for k in keys]
    old, new = old.sort_by(order), new.sort_by(order)
    for name in old.schema.names:
        a, b = old[name], new[name]
        if not pa.types.is_floating(a.type) or name in keys:
            if not a.equals(b):
                return True
            continue
        if not pc.equal(pc.is_null(a), pc.is_null(b)).to_numpy().all():
            return True
        x = a.to_numpy(zero_copy_only=False).astype(np.float64)
        y = b.to_numpy(zero_copy_only=False).astype(np.float64)
        both_nan = np.isnan(x) & np.isnan(y)
        with np.errstate(invalid="ignore"):
            finite = np.isfinite(x) & np.isfinite(y)  # an infinite `b` widens it to anything
            near = finite & (np.abs(x - y) <= ABS_TOL + REL_TOL * np.abs(y))
        if not (near | both_nan | (x == y)).all():  # `x == y`: the same infinity
            return True
    return False


def within(old: Path, new: Path, fields: Sequence[str], *, new_snapshot: bool) -> str:
    """#637 Decisions 1, 2: the line when the environment differs; values only, no bytes.

    It names the `fields` that differed and, after the verdict, the outputs only the new run
    has, which a newer engine may write without the verdict changing (#867)."""
    manifest, fresh = read(old), read(new)
    was, now = manifest["outputs"], fresh["outputs"]
    head = f"environment differs ({', '.join(fields)}); "
    names = _only_new(manifest, fresh)
    extra = f"; only in the new run: {', '.join(names)}" if names else ""
    beyond = []
    for name in sorted(k for k in was if not k.startswith("source/")):
        keys, hashes = _KEYS.get(name), was[name]
        kept = old / name  # the reproduced run's file, as it was sealed (5.9.2 `outputs`)
        if name not in now or not kept.is_file() or _sha256(kept) != hashes.get("physical_sha256"):
            beyond.append(name)
        elif keys is None:  # a table of no known key: its value hash, else its bytes, exactly
            kind = "value_sha256" if "value_sha256" in hashes else "physical_sha256"
            if hashes.get(kind) != now[name].get(kind):
                beyond.append(name)
        elif _beyond(pq.read_table(kept), pq.read_table(new / name), keys):
            beyond.append(name)
    if beyond:
        line = head + "outputs differ beyond tolerance: " + "; ".join(beyond) + extra
        return line + _unrecorded(manifest, new_snapshot)  # #815 Decisions 2
    return head + f"outputs within tolerance ({_TOLERANCE})" + extra


def rerun(folder: Path, *, new_snapshot: bool) -> tuple[str, str]:
    """The new run's id and the comparison line (5.9.4) once `folder`'s run ran again."""
    manifest = read(folder)
    if "source/command.json" in manifest["outputs"] and not _saved(folder).is_file():  # #919, 44
        raise ReplayError(
            what=f"run {folder.name} was made by `nexusbt backtest`, and source/command.json is"
            " not in it", where=f"run {folder.name}", subject=f"run {folder.name}",
            why="rerun calls the command that source/command.json keeps (5.9.3)",
            fix="restore the file, or run the command again", more="spec 5.9.3",
            layer=f"your code — run {folder.name} source/command.json",
        )  # fmt: skip
    entry = (manifest.get("source") or {}).get("entry")
    if not entry or not (folder / "source" / entry).is_file():
        raise unavailable(folder.name, manifest, f"run {folder.name} kept no entry file in source/")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "result.json"
        args = [sys.executable, "-c", _CHILD, str(folder), str(out), *(["new"] * new_snapshot)]
        done = subprocess.run(args, check=False)  # noqa: S603 - this interpreter, no shell
        if not out.is_file():
            raise RuntimeError(f"rerun of {folder.name}: the new process ended {done.returncode}")
        result = json.loads(out.read_text(encoding="utf-8"))
    if "error" in result:
        raise _error(result["error"])
    h6 = _H6.search(folder.name)
    runs = [(r, read(folder.parent / r)) for r in result["sealed"]]
    same = [(r, m) for r, m in runs if m["kind"] == manifest["kind"]]
    match = [(r, m) for r, m in same if h6 and (s := _H6.search(r)) and s[1] == h6[1]] or same
    if not match:
        raise RuntimeError(f"rerun of {folder.name}: it sealed no {manifest['kind']} run")
    new_id, new_manifest = match[0]
    now = new_manifest.get("environment") or {}
    if fields := environment_differs(folder, project(), now):  # 5.9.4: another environment
        return new_id, within(folder, folder.parent / new_id, fields, new_snapshot=new_snapshot)
    return new_id, compare(manifest, new_manifest, new_snapshot=new_snapshot)
