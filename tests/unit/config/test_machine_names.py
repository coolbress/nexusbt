"""A string that holds this machine's host name or its user's name is `"<local path>"` in a
shareable file (spec 5.9.2, 5.9.3; #1003 Decisions 2 to 4), whatever its shape. The names are
made up: the test gives them to the engine as this machine's."""

from __future__ import annotations

import getpass
import socket
from pathlib import Path

import pytest

from nexusbt.config import _load_layers, _manifest_settings
from nexusbt.config._places import Place, _shared
from nexusbt.contracts import LOCAL
from nexusbt.contracts._machine import names_this_machine

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def alice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A machine `Alice-MBP.local` whose user is `alice`, with her home folder."""
    monkeypatch.setattr(socket, "gethostname", lambda: "Alice-MBP.local")
    monkeypatch.setattr(getpass, "getuser", lambda: "alice")
    monkeypatch.setenv("HOME", str(tmp_path / "alice"))
    monkeypatch.delenv("NEXUSBT_DATA_ROOT", raising=False)


@pytest.mark.parametrize(
    ("text", "held"),
    [
        ("built on alice-mbp", True),  # the host name without its domain part
        ("built on ALICE-MBP.LOCAL", True),  # with it, in any letter case
        ("alice's calendar", True),  # the user's name as a word
        ("alice_tools", True),  # `_` parts words, as `-` and `.` do
        ("malice", False),  # inside a longer word: not her name
        ("alicea", False),
        ("exchange calendar", False),
        ("", False),
    ],
)
def test_a_name_is_matched_as_a_whole_word_in_any_letter_case(text: str, held: bool) -> None:
    """Decision 3."""
    assert names_this_machine(text) is held


def test_a_user_named_me_hides_built_by_me(monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 3: no shortest length; it hides too much and leaks nothing."""
    monkeypatch.setattr(getpass, "getuser", lambda: "me")
    assert names_this_machine("built by me")


def test_an_unread_user_name_leaves_the_host_s_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """`getpass` finds no name in some environments: the host name is still read."""

    def unread() -> str:
        raise OSError("no user name")

    monkeypatch.setattr(getpass, "getuser", unread)
    assert names_this_machine("built on alice-mbp")


def test_params_keep_this_machine_s_names_as_written() -> None:
    """Decision 4: `params` stay as the person wrote them (5.9.3); a path in them is still
    masked by its shape, as before (#919)."""
    assert _shared("params", {"who": "alice"}, Place.DEFAULT, None) == {"who": "alice"}
    assert _shared("params", {"alice": 1}, Place.DEFAULT, None) == {"alice": 1}
    held = {"who": "alice", "file": "/home/x/p.csv"}
    assert _shared("params", held, Place.DEFAULT, None) == {"who": "alice", "file": LOCAL}


def test_a_setting_that_names_this_machine_is_masked_whole(tmp_path: Path) -> None:
    """Decisions 2 and 4: under a key that is not a path key, in a list too, and the value a
    closer place replaced; a name of the project that is hers."""
    path = tmp_path / "nexusbt.toml"
    text = '[project]\nname = "alice-notes"\n[universe]\nexclude = ["alice-pick"]\n'
    path.write_text(text, encoding="utf-8")
    layers = [(Place.CLI, {"universe": {"exclude": ["005930", "picked by Alice"]}})]
    config = _load_layers(path, run=layers, markets={"KR": "KRW"})
    found = _manifest_settings(config)
    shown = found["config"]
    assert shown["project.name"]["value"] == "<local path>"
    assert shown["universe.exclude"]["value"] == ["005930", "<local path>"]
    (replaced,) = (o for o in found["config_overrides"] if o["key"] == "universe.exclude")
    assert replaced["replaced"] == [{"value": ["<local path>"], "place": "nexusbt.toml"}]
