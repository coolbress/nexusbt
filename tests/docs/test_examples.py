"""The examples under `examples/` run as a person runs them (spec 8.5).

Not marked `examples`: that marker leaves a test out of `ci / test`, the required check, and
8.5 has these in it too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def nexusbt(folder: Path, *args: str) -> str:
    """The installed `nexusbt` program in `folder`; its output, failing when it stops."""
    program = shutil.which("nexusbt", path=str(Path(sys.executable).parent))
    assert program is not None
    done = subprocess.run(  # noqa: S603 - this environment's program, no shell
        [program, *args], cwd=folder, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_mom_kr_backtest_runs(tmp_path: Path) -> None:
    """T3.37's "Done means" (#927): on the demo snapshot, `nexusbt backtest
    examples/strategies/mom_kr.py` runs to its end and prints the first screen. The factor the
    strategy ranks on is imported from its own file, so the run keeps that file."""
    for part in ("factors", "strategies"):
        shutil.copytree(ROOT / "examples" / part, tmp_path / "examples" / part,
                        ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
    nexusbt(tmp_path, "init", "--demo")
    lines = nexusbt(tmp_path, "backtest", "examples/strategies/mom_kr.py").splitlines()

    # the demo snapshot's last session: the run did not end early
    assert lines[0].startswith("mom_kr · ")
    assert " → 2019-12-30 (" in lines[0]
    # every month end of the period, the first year's empty decisions too (3.9, #1058)
    assert ", 59 decisions)" in lines[0]
    assert any(line.startswith("return    CAGR ") for line in lines)
    run_id = lines[-1].removeprefix("run ")
    folder = tmp_path / "runs" / run_id
    assert json.loads((folder / "manifest.json").read_text("utf-8"))["params"] == {"n": 5}
    kept = folder / "source" / "examples" / "factors" / "momentum.py"
    assert kept.read_bytes() == (ROOT / "examples" / "factors" / "momentum.py").read_bytes()


def readme_blocks(name: str, heading: str) -> list[str]:
    """The ```bash blocks of the section `## heading` of the file `name`."""
    text = (ROOT / name).read_text("utf-8")
    section = text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
    return re.findall(r"^```bash\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)


def test_readme_first_five_minutes(tmp_path: Path) -> None:
    """T1.20's "Done means" (#260): the commands of the README's "First five minutes", pasted
    as they are into one shell, run to their ends, the next steps after them too.

    The first block (clone and install) needs the network and is not run: its text is checked,
    and a folder holding `examples/` and this environment as `.venv` stands for what it makes."""
    install, walk, next_steps = readme_blocks("README.md", "First five minutes")
    assert readme_blocks("README.ko.md", "첫 5분") == [install, walk, next_steps]
    assert install == (
        "git clone https://github.com/coolbress/nexusbt\nuv sync --locked --project nexusbt\n"
    )
    shutil.copytree(ROOT / "examples", tmp_path / "nexusbt" / "examples",
                    ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
    (tmp_path / "nexusbt" / ".venv").symlink_to(sys.prefix)
    # on standard input, as a paste arrives; stops at the first command that fails
    done = subprocess.run(
        ["/bin/bash", "-eo", "pipefail"], input=walk + next_steps, cwd=tmp_path,
        env=os.environ | {"TMPDIR": str(tmp_path)}, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr

    # what each command prints, in the section's order
    said = iter(done.stdout.splitlines())
    for expected in (
        "wrote nexusbt.toml and the demo snapshot",  # init --demo
        "snapshot   synth-",  # doctor
        " → 2019-12-30 (",  # the first screen: the run reached the snapshot's last session
        "return    CAGR ",
        "outputs identical (value, physical)",  # rerun
        "0 errors, 0 warnings at level full",  # tds check
        "factor  screen as of ",  # screening
    ):
        assert any(expected in line for line in said), f"missing, or out of order: {expected}"
