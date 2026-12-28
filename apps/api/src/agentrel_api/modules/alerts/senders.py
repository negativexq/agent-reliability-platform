"""Sends one alert payload to one channel (ADR-0019).

A `DeliveryError` says whether trying again can help: 429, 5xx, timeouts and connection
errors can; any other answer or a configuration problem cannot.
"""

import hashlib
import hmac
import json
import os
import re
import smtplib
import time
from email.message import EmailMessage
from typing import Any

import httpx

from agentrel_api.core.config import get_settings
from agentrel_api.modules.integrations.ssrf import UnsafeEndpoint, check_url, guarded_transport

SECRET_REF = re.compile(r"^secret:([A-Z0-9_]{1,64})$")
USER_AGENT = "AgentReliability-Alerts/1"


class DeliveryError(Exception):
    def __init__(self, message: str, *, retryable: bool, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


def secret(ref: str) -> str:
    m = SECRET_REF.match(ref or "")
    if not m:
        raise DeliveryError("expected a secret reference 'secret:NAME'", retryable=False)
    value = os.environ.get(f"AGENTREL_SECRET_{m.group(1)}")
    if not value:
        raise DeliveryError(
            f"secret '{m.group(1)}' is not configured (set AGENTREL_SECRET_{m.group(1)})", retryable=False
        )
    return value


def check_alert_url(url: str, *, resolve: bool = True) -> None:
    try:
        check_url(url, resolve=resolve, allowlist=get_settings().alert_hosts)
    except UnsafeEndpoint as exc:
        raise DeliveryError(f"{exc} (see AGENTREL_ALLOWED_ALERT_HOSTS)", retryable=False) from exc


def sign(key: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(key.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


# ----------------------------------------------------------------------------- message text


def key_title(k: dict[str, Any]) -> str:
    return f"{k.get('what')} {k.get('name')} ends on {str(k.get('ends_at'))[:10]}"


def digest_title(d: dict[str, Any]) -> str:
    by = d["severities"]  # the database keeps no order
    many = ", ".join(f"{by[s]} {s}" for s in ("critical", "high", "medium", "low") if s in by)
    return f"{d['count']} more alert{'s'[: d['count'] != 1]}" + (f": {many}" if many else "")


def subject(payload: dict[str, Any]) -> str:
    """One line: a name with a line break in it would end an e-mail's header."""
    return " ".join(_subject(payload).split())


def _subject(payload: dict[str, Any]) -> str:
    if payload.get("event") == "alert.test":
        return "[AgentReliability] Test alert"
    if payload.get("digest"):
        return f"[AgentReliability] {digest_title(payload['digest'])}"
    if payload.get("incident"):
        i = payload["incident"]
        state = "resolved" if payload.get("event") == "incident.resolved" else "opened"
        sev = str(i.get("severity", "")).upper()
        return f"[AgentReliability] {sev} {i.get('ref', '')} {state}: {i.get('title', '')}"[:250]
    if d := payload.get("deployment"):
        where = f"{d.get('agent', {}).get('slug')} {d.get('version')} in {d.get('environment')}"
        what = "rolled back" if payload.get("event") == "deployment.rolled_back" else "unhealthy"
        return f"[AgentReliability] HIGH deployment {what}: {where}"[:250]
    if k := payload.get("key"):
        return f"[AgentReliability] HIGH {key_title(k)}"[:250]
    f = payload.get("finding") or {}
    verb = {"finding.opened": "", "finding.acknowledged": "acknowledged: ", "finding.resolved": "resolved: "}
    sev = str(f.get("severity", "")).upper()
    return f"[AgentReliability] {sev} {verb.get(payload.get('event', ''), '')}{f.get('title', '')}"[:250]


def lines(payload: dict[str, Any]) -> list[str]:
    if payload.get("event") == "alert.test":
        return ["This is a test alert from AgentReliability. The channel works."]
    if g := payload.get("digest"):
        return _digest_lines(g, payload.get("url"))
    if payload.get("incident"):
        return _incident_lines(payload)
    if d := payload.get("deployment"):
        what = f"{d.get('agent', {}).get('slug')} {d.get('version')}"
        back = payload.get("event") == "deployment.rolled_back"
        out = [
            f"{what} is being rolled back in {d.get('environment')}, by the platform itself"
            if back
            else f"{what} serves {d.get('environment')} and is unhealthy",
            f"Reason: {d.get('reason')}",
            f"Deployed: {d.get('deployed_at')}",
        ]
        return [*out, payload["url"]] if payload.get("url") else out
    if k := payload.get("key"):
        out = [
            key_title(k),
            f"Of: {k.get('of')}" + (f" · starts with {k['prefix']}" if k.get("prefix") else ""),
            f"Ends: {k.get('ends_at')}",
            "What uses it stops working then. Make a new one, change it there, and revoke this one.",
        ]
        return [*out, payload["url"]] if payload.get("url") else out
    f = payload.get("finding") or {}
    agent, monitor, gateway = f.get("agent") or {}, f.get("monitor") or {}, f.get("gateway") or {}
    source = f"tool gateway: {gateway.get('name')}" if gateway else f"monitor: {monitor.get('slug')}"
    out = [
        f"{f.get('title', '')}",
        f"Severity: {f.get('severity')} · status: {f.get('status')} · occurrences: {f.get('occurrences')}",
        f"Agent: {agent.get('slug')} · {source}",
        f"First seen: {f.get('first_seen_at')} · last seen: {f.get('last_seen_at')}",
    ]
    res = f.get("resolution") or {}
    if payload.get("event") == "finding.acknowledged" and res.get("acknowledged_by"):
        out.append(
            f"Acknowledged by {res['acknowledged_by']}" + (f": {res['note']}" if res.get("note") else "")
        )
    if payload.get("event") == "finding.resolved" and res.get("resolved_by"):
        out.append(f"Resolved by {res['resolved_by']}" + (f": {res['note']}" if res.get("note") else ""))
    if payload.get("url"):
        out.append(payload["url"])
    return out


def _digest_lines(g: dict[str, Any], url: str | None) -> list[str]:
    out = [f"Many alerts came at once, so these are in one message. The first was at {g['since']}."]
    for a in g["alerts"]:
        verb = str(a["event"]).partition(".")[2].replace("_", " ")
        # one line each: a long title must not push the others out of the message
        out.append(f"{str(a['severity']).upper()} {verb}: {' '.join(str(a['title']).split())[:100]}")
    if (rest := g["count"] - len(g["alerts"])) > 0:
        out.append(f"and {rest} more")
    return [*out, url] if url else out


def _incident_lines(payload: dict[str, Any]) -> list[str]:
    i = payload["incident"]
    agent = i.get("agent") or {}
    out = [
        f"{i.get('ref', '')} {i.get('title', '')}",
        f"Severity: {i.get('severity')} · status: {i.get('status')} · findings: {i.get('findings')}",
        f"Agent: {agent.get('slug')} · owner: {i.get('owner') or 'nobody yet'}",
        f"Opened: {i.get('opened_at')}",
    ]
    before = i.get("happened_before") or {}
    if payload.get("event") == "incident.opened" and before.get("count"):
        more = before["count"] - len(before["refs"])
        out.append(f"Happened before: {', '.join(before['refs'])}" + (f" and {more} more" if more else ""))
    res = i.get("resolution") or {}
    if payload.get("event") == "incident.resolved" and res.get("resolved_by"):
        out.append(f"Resolved by {res['resolved_by']}: {res.get('note', '')}")
        if res.get("root_cause"):
            out.append(f"Root cause: {res['root_cause']}")
    if payload.get("url"):
        out.append(payload["url"])
    return out


# ----------------------------------------------------------------------------- channels


send_transport: httpx.BaseTransport | None = None  # injectable for tests


def _post(url: str, body: bytes, headers: dict[str, str]) -> int:
    check_alert_url(url, resolve=True)  # DNS is checked again at send time...
    try:
        # ...and the connection goes to the address that passed the check
        with httpx.Client(transport=send_transport or guarded_transport()) as client:
            r = client.post(
                url,
                content=body,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers},
                timeout=get_settings().alert_timeout_s,
                follow_redirects=False,
            )
    except httpx.TimeoutException as exc:
        raise DeliveryError(f"timed out: {exc}", retryable=True) from exc
    except httpx.HTTPError as exc:
        raise DeliveryError(f"{type(exc).__name__}: {exc}", retryable=True) from exc
    if 200 <= r.status_code < 300:
        return r.status_code
    retry = r.status_code == 429 or r.status_code >= 500
    raise DeliveryError(
        f"receiver answered {r.status_code}: {r.text[:200]}", retryable=retry, status=r.status_code
    )


def send_webhook(cfg: dict[str, Any], payload: dict[str, Any], delivery_id: str) -> dict[str, Any]:
    body = json.dumps({**payload, "delivery_id": delivery_id}, separators=(",", ":"), default=str).encode()
    ts = str(int(time.time()))
    headers = {
        "X-AgentRel-Event": str(payload.get("event")),
        "X-AgentRel-Delivery": delivery_id,
        "X-AgentRel-Timestamp": ts,
    }
    if cfg.get("signing_secret_ref"):
        headers["X-AgentRel-Signature"] = sign(secret(cfg["signing_secret_ref"]), ts, body)
    return {"status": _post(cfg["url"], body, headers)}


def _slack_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_message(payload: dict[str, Any]) -> dict[str, Any]:
    # names come from people and agents: `<!channel>` in one would call everybody
    title, text = _slack_text(subject(payload)), [_slack_text(line) for line in lines(payload)]
    head, rest = text[0], text[1:]
    return {
        "text": title,  # notification fallback
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join([head, *rest])[:2900]}},
        ],
    }


def send_slack(cfg: dict[str, Any], payload: dict[str, Any], delivery_id: str) -> dict[str, Any]:
    url = secret(cfg["url_ref"])  # an incoming-webhook URL is a credential
    body = json.dumps(slack_message(payload), default=str).encode()
    return {"status": _post(url, body, {})}


def send_email(cfg: dict[str, Any], payload: dict[str, Any], delivery_id: str) -> dict[str, Any]:
    s = get_settings()
    if not s.smtp_host:
        raise DeliveryError("SMTP is not configured (set AGENTREL_SMTP_HOST)", retryable=False)
    msg = EmailMessage()
    msg["Subject"] = subject(payload)
    msg["From"] = s.smtp_from
    msg["To"] = ", ".join(cfg["to"])
    msg["X-AgentRel-Delivery"] = delivery_id
    msg.set_content("\n".join(lines(payload)) + "\n")
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.alert_timeout_s) as smtp:
            if s.smtp_starttls:
                smtp.starttls()
            if s.smtp_username:
                smtp.login(s.smtp_username, s.smtp_password or "")
            refused = smtp.send_message(msg)
    except smtplib.SMTPRecipientsRefused as exc:
        raise DeliveryError(f"recipients refused: {list(exc.recipients)}", retryable=False) from exc
    except smtplib.SMTPAuthenticationError as exc:
        raise DeliveryError(f"SMTP authentication failed: {exc.smtp_code}", retryable=False) from exc
    except (TimeoutError, smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"SMTP: {type(exc).__name__}: {exc}", retryable=True) from exc
    if refused:
        raise DeliveryError(f"recipients refused: {sorted(refused)}", retryable=False)
    return {"status": 250}


SENDERS = {"webhook": send_webhook, "slack": send_slack, "email": send_email}


def send(kind: str, cfg: dict[str, Any], payload: dict[str, Any], delivery_id: str) -> dict[str, Any]:
    return SENDERS[kind](cfg, payload, delivery_id)
