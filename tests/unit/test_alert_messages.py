"""What people and agents name things must not act in an alert."""

from email.message import EmailMessage

from agentrel_api.modules.alerts.senders import lines, slack_message, subject
from agentrel_api.modules.alerts.service import subject_title


def _finding(title):
    return {
        "event": "finding.opened",
        "finding": {"title": title, "severity": "high", "agent": {"slug": "a"}, "monitor": {"slug": title}},
    }


def test_a_line_break_in_a_name_does_not_stop_the_email():
    line = subject(_finding("Refunds\r\nBcc: x@evil.test"))
    EmailMessage()["Subject"] = line  # refuses line breaks
    assert "Refunds Bcc: x@evil.test" in line


def test_a_name_cannot_call_the_whole_slack_channel():
    sent = str(slack_message(_finding("<!channel> & <https://evil.test|here>")))
    assert "<" not in sent and "&lt;!channel&gt; &amp;" in sent


def test_a_deployment_alert_has_a_title():
    d = {"agent": {"slug": "cs"}, "version": "1.2.0", "environment": "production", "reason": "no answer"}
    title = subject_title({"event": "deployment.unhealthy", "deployment": d})
    assert title == "cs 1.2.0 in production: no answer"


def test_a_rollback_by_itself_does_not_read_like_an_outage():
    d = {
        "agent": {"slug": "cs"},
        "version": "1.2.0",
        "environment": "production",
        "reason": "going back to 1.1",
    }
    back = {"event": "deployment.rolled_back", "deployment": d}
    assert "deployment rolled back: cs 1.2.0" in subject(back)
    assert lines(back)[0] == "cs 1.2.0 is being rolled back in production, by the platform itself"
    assert "unhealthy" in subject({**back, "event": "deployment.unhealthy"})
