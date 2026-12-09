"""The test folders that are not packages import their modules by base name, so two test files
with one name break a run that collects them together (CI runs `pytest` over all of them)."""

from collections import defaultdict
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]


def test_no_two_test_modules_share_a_name_outside_a_package():
    seen: dict[str, list[str]] = defaultdict(list)
    for f in TESTS.rglob("test_*.py"):
        if not (f.parent / "__init__.py").exists():
            seen[f.name].append(str(f.relative_to(TESTS)))
    assert {n: p for n, p in seen.items() if len(p) > 1} == {}
