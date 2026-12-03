"""This machine's names, which a shareable file of a run does not hold (5.9.3): its host name,
with and without its domain part, and its user's name, as `getpass` and the home folder give
it (#1003 Decisions 2 and 3). They are read when a value is masked, never written."""

from __future__ import annotations

import getpass
import re
import socket
from contextlib import suppress
from pathlib import Path


def _names() -> set[str]:
    host = socket.gethostname()
    found = {host, host.split(".", 1)[0]}
    with suppress(OSError, KeyError):  # no user name in the environment, nor in the password file
        found.add(getpass.getuser())
    with suppress(RuntimeError, KeyError):  # no home folder to be found
        found.add(Path.home().name)
    return {name for name in found if name}


def names_this_machine(text: str) -> bool:
    """Whether `text` holds one of this machine's names as a whole word, in any letter case
    (Decision 3): a letter or a digit next to it makes it part of another word, so `malice`
    does not hold `alice`; `-`, `_` and `.` part words. There is no shortest name."""
    names = sorted(_names(), key=len, reverse=True)
    if not names or not text:
        return False
    either = "|".join(map(re.escape, names))
    return re.search(rf"(?<![^\W_])(?:{either})(?![^\W_])", text, re.IGNORECASE) is not None
