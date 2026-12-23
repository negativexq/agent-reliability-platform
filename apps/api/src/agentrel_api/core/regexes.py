"""Regular expressions a user wrote, matched with a time limit.

Python's `re` backtracks: `^(a+)+$` takes seconds on 26 characters and doubles with each one more.
Meanwhile it holds the interpreter, so every other thread stands still, also the one that renews the
job's lease. RE2 would not, but it reads `\\b` and `\\w` as ASCII only: `\\bücret\\b` would stop matching,
and a forbidden word would pass. So a pattern that can backtrack runs in a process of its own (about
10 ms), which can be ended.
"""

import json
import re
import subprocess
import sys

TIME_LIMIT_S = 2.0
_CODE = (
    "import json, re, sys\n"
    "p, t, f = json.load(sys.stdin)\n"
    "m = re.search(p, t, f)\n"
    "json.dump(m and m.group(0), sys.stdout)\n"
)


def _can_backtrack(pattern: str) -> bool:
    """Whether matching may take more than one pass per position: something repeats or is optional,
    or a group has alternatives or is referred to again."""
    return bool(re.search(r"[*+{?]", pattern) or ("(" in pattern and re.search(r"\||\\\d", pattern)))


class TookTooLong(Exception):  # noqa: N818 - says what happened
    def __init__(self, pattern: str):
        super().__init__(f"the pattern {pattern[:200]!r} took longer than {TIME_LIMIT_S:g} s on this text")


def search(pattern: str, text: str, flags: int = 0) -> str | None:
    """What the pattern matches in the text, or None. Raises `re.error` and `TookTooLong`."""
    compiled = re.compile(pattern, flags)
    if not _can_backtrack(pattern):
        m = compiled.search(text)
        return m.group(0) if m else None
    try:
        done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program, the pattern as data
            [sys.executable, "-I", "-S", "-c", _CODE],
            input=json.dumps([pattern, text, int(flags)]).encode(),
            capture_output=True,
            timeout=TIME_LIMIT_S,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise TookTooLong(pattern) from exc
    out: str | None = json.loads(done.stdout)
    return out
