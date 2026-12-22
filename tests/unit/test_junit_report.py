"""The JUnit report a pipeline reads: valid XML whatever an agent said."""

from xml.etree import ElementTree

import pytest
from agentrel_cli.main import junit_xml


def _case(status, **kw):
    return {
        "case_key": "c",
        "repeat_index": 0,
        "category": "k",
        "latency_ms": 12,
        "failures": [],
        **kw,
        "status": status,
    }


@pytest.mark.parametrize(
    "said",
    [
        """output does not contain any of ["it's"]""",
        '<b> & ]]> "quoted"',
        "a control \x00\x1b[31m character",
        "half a pair \ud800",
        "iade tamamlandı ✓",
    ],
)
def test_the_report_is_valid_whatever_the_message_says(said):
    cases = [
        _case("failed", failures=[said, "second"]),
        _case("error", error=said),
        _case("cancelled"),
        _case("passed"),
    ]
    text = junit_xml({"id": said}, [{**c, "case_key": said} for c in cases])
    root = ElementTree.fromstring(text.encode())  # noqa: S314 - our own report
    assert (root.get("tests"), root.get("failures"), root.get("errors")) == ("4", "1", "1")
    failed, error, skipped, passed = root
    assert failed.find("failure").get("message") in failed.find("failure").text
    assert error.find("error") is not None and skipped.find("skipped") is not None and not list(passed)
    if said.isprintable():
        assert failed.find("failure").get("message") == said
