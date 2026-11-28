"""G-132 restated (spec 8.2, E14): data that stops being readable during a run.

Run it: `uv run python tests/golden/check/G-132.py` prints one line per fact. The case has no
arithmetic: what the run does when a read fails is a list of facts, held here as written. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from typing import Any


def row(fact: str, value: Any) -> dict[str, Any]:
    return {"fact": fact, "value": value}


ROWS = (
    row("error", "E14"),
    row("error_names_dataset", "bars"),
    row("error_names_file", True),
    row("index_row_status", "aborted"),
    row("sealed_written", False),
    row("scenario_replays_on_earlier_reads", 0),
    row("later_steps_on_earlier_reads", 0),
)

if __name__ == "__main__":
    print(*map("{0[fact]:<34} {0[value]}".format, ROWS), sep="\n")
