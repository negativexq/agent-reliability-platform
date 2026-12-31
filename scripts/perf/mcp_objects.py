"""How real MCP servers name the record a call is about (ADR-0073).

    uv run python scripts/perf/mcp_objects.py --schemas DIR

No server is run: the schemas are read from the servers' repositories. How to get them, and the plan:
docs/research/mcp-objects-plan.md. Which argument names which object was decided by hand, and is below.
"""

import argparse
import ast
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentrel_guardrails.engine import ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import can_be_an_id, load_policy

Tools = dict[str, dict[str, str]]  # tool -> path of an argument -> what is said about it
must: set[tuple[str, str]] = set()  # (tool, argument) without which there is no call
schemas: dict[str, dict[str, Any]] = {}  # the tool's own, of the servers that have them as a file


def leaves(schema: Any, root: Any, at: str = "", depth: int = 0) -> Iterator[tuple[str, str]]:
    """Every place of a schema that may hold a value, with its description."""
    if not isinstance(schema, dict) or depth > 8:
        return
    if "$ref" in schema:
        here = root
        for step in schema["$ref"].removeprefix("#/").split("/"):
            here = here[step]
        schema = {**here, **{k: v for k, v in schema.items() if k != "$ref"}}
    inner = False
    for k, v in (schema.get("properties") or {}).items():
        inner = True
        yield from leaves(v, root, f"{at}.{k}".lstrip("."), depth + 1)
    if isinstance(schema.get("items"), dict):
        inner = True
        yield from leaves(schema["items"], root, f"{at}.*", depth + 1)
    for some in ("anyOf", "oneOf", "allOf"):
        for s in schema.get(some) or []:
            for p, d in leaves(s, root, at, depth + 1):
                inner = inner or p != at
                yield p, d or str(schema.get("description") or "")
    if at and not inner:
        yield at, str(schema.get("description") or "")


def merged(found: Iterator[tuple[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p, d in found:
        out[p] = out.get(p) or d
    return out


def github(d: Path) -> Tools:
    """One file for each tool. Eight tools have a second one, for a variant or for what they answer."""
    out: Tools = {}
    for f in sorted((d / "github").glob("*.snap")):
        t = json.loads(f.read_text())
        said = merged(leaves(t.get("inputSchema"), t.get("inputSchema")))
        schemas.setdefault(t["name"], t.get("inputSchema") or {})
        must.update((t["name"], r) for r in (t.get("inputSchema") or {}).get("required") or [])
        out[t["name"]] = {**said, **out.get(t["name"], {})}
    return out


def sentry(d: Path) -> Tools:
    read = json.loads((d / "sentry/toolDefinitions.json").read_text())
    must.update((t["name"], r) for t in read for r in t["inputSchema"].get("required") or [])
    schemas.update({t["name"]: t["inputSchema"] for t in read})
    return {t["name"]: merged(leaves(t["inputSchema"], t["inputSchema"])) for t in read}


def notion(d: Path) -> Tools:
    """The server makes a tool of each operation: its parameters and the fields of its body."""
    api = json.loads((d / "notion/openapi.json").read_text())
    out: Tools = {}
    for ways in api["paths"].values():
        for op in ways.values():
            if not isinstance(op, dict) or "operationId" not in op:
                continue
            said: dict[str, str] = {}
            for p in op.get("parameters") or []:
                if "$ref" in p:
                    p = api["components"]["parameters"][p["$ref"].split("/")[-1]]
                if p["in"] != "header":
                    said[p["name"]] = p.get("description", "")
                    if p.get("required"):
                        must.add((op["operationId"], p["name"]))
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {})
            said.update(merged(leaves(body.get("schema"), api)))
            asked = (body.get("schema") or {}).get("required") or []
            must.update((op["operationId"], k) for k in said if k.split(".")[0] in asked)
            out[op["operationId"]] = said
    return out


def atlassian(d: Path) -> Tools:
    """The signatures of the functions that are marked as tools. The text is parsed and not run."""
    out: Tools = {}
    for name in ("jira", "confluence"):
        for f in ast.parse((d / f"atlassian/{name}.py").read_text()).body:
            if not isinstance(f, ast.AsyncFunctionDef) or not any(
                ".tool" in ast.unparse(x) for x in f.decorator_list
            ):
                continue
            args = [a for a in (*f.args.args, *f.args.kwonlyargs) if a.arg != "ctx"]
            text = {a.arg: ast.unparse(a.annotation) if a.annotation else "" for a in args}
            said = {k: re.search(r"description=(.*)", v, re.S) for k, v in text.items()}
            out[f"{name}_{f.name}"] = {k: m.group(1) if m else "" for k, m in said.items()}
            given = {a.arg for a in f.args.args[len(f.args.args) - len(f.args.defaults) :]}
            free = {k for k, v in text.items() if "default=" in v}
            must.update((f"{name}_{f.name}", k) for k in text if k not in given | free)
    return out


def slack(d: Path) -> Tools:
    """Copied by hand from src/slack/index.ts."""
    thread = {"channel_id": "", "thread_ts": ""}
    out = {
        "slack_list_channels": {"limit": "", "cursor": ""},
        "slack_post_message": {"channel_id": "", "text": ""},
        "slack_reply_to_thread": {**thread, "text": ""},
        "slack_add_reaction": {"channel_id": "", "timestamp": "", "reaction": ""},
        "slack_get_channel_history": {"channel_id": "", "limit": ""},
        "slack_get_thread_replies": thread,
        "slack_get_users": {"cursor": "", "limit": ""},
        "slack_get_user_profile": {"user_id": ""},
    }
    must.update((t, a) for t, args in out.items() for a in args if a not in ("limit", "cursor"))
    return out


# ------------------------------------------------------------ the decisions


@dataclass
class Server:
    read: Any
    # argument, or "tool:argument" where one tool means something else by it -> the object it names, and the
    # other arguments without which its value does not mean one record
    names: dict[str, tuple[str, str]]
    # an argument that looks like a name and is none, with the reason
    not_: dict[str, str]
    # the same record said another way in the same tool: either this or the other
    or_: set[str] = field(default_factory=set)
    # an argument that names records, and whose value is not simply one id
    form: dict[str, str] = field(default_factory=dict)
    not_seen: dict[str, str] = field(default_factory=dict)  # tool -> why
    no_record: set[str] = field(default_factory=set)
    # also may hold the name of another record, in a text
    text: set[str] = field(default_factory=set)
    must: set[tuple[str, str]] = field(default_factory=set)
    schemas: dict[str, dict[str, Any]] = field(default_factory=dict)


PART = "a part of its repository, and has the owner that has"
NEW = "a new name for something"
FILTER = "narrows a list"
CONFIG = "how the server is set up, nobody's record"
SEARCH, ALL, ME = "a search", "a list of everything", "the user of the session"
LIST, ID_OR_NAME, JSON = "several ids in one text", "an id, or a name or address for it", "a JSON text"
IN_REPO = "owner repo"

SERVERS = {
    "GitHub": Server(
        github,
        names={
            "repo": ("repository", "owner"),
            "item_repo": ("repository", "item_owner"),
            "parent_repo": ("repository", "parent_owner"),
            "related_repo": ("repository", "related_owner"),
            "items.*.item_repo": ("repository", "items.*.item_owner"),
            "projects_get:owner": ("account", ""),
            "projects_list:owner": ("account", ""),
            "projects_write:owner": ("account", ""),
            "org": ("account", ""),
            "organization": ("account", ""),
            "enterprise": ("enterprise", ""),
            "issue_number": ("issue", IN_REPO),
            "projects_write:issue_number": ("issue", "item_owner item_repo"),
            "items.*.issue_number": ("issue", "items.*.item_owner items.*.item_repo"),
            "duplicate_of": ("issue", IN_REPO),
            "parent_issue_number": ("issue", "parent_owner parent_repo"),
            "related_issue_number": ("issue", "related_owner related_repo"),
            "sub_issue_id": ("issue", ""),
            "after_id": ("issue", ""),
            "before_id": ("issue", ""),
            "pullNumber": ("pull request", IN_REPO),
            "pull_number": ("pull request", IN_REPO),
            "pull_request_number": ("pull request", "item_owner item_repo"),
            "comment_id": ("issue comment", IN_REPO),
            "add_pull_request_review_comment_reaction:comment_id": ("review comment", IN_REPO),
            "remove_pull_request_review_comment_reaction:comment_id": ("review comment", IN_REPO),
            "hide_pull_request_review_comment:comment_id": ("review comment", IN_REPO),
            "unhide_pull_request_review_comment:comment_id": ("review comment", IN_REPO),
            "commentId": ("review comment", IN_REPO),
            "review_id": ("review", "owner repo pullNumber"),
            "threadId": ("review thread", ""),
            "threadID": ("review thread", ""),
            "dismiss_notification:threadID": ("notification", ""),
            "notificationID": ("notification", ""),
            "reaction_id": ("reaction", IN_REPO),
            "discussionNumber": ("discussion", IN_REPO),
            "commentNodeID": ("discussion comment", ""),
            "issue_artifact_read:artifact_number": ("issue artifact", "owner repo issue_number"),
            "issue_artifact_write:artifact_number": ("issue artifact", "owner repo issue_number"),
            "pull_request_artifact_read:artifact_number": ("pull request artifact", "owner repo pull_number"),
            "pull_request_artifact_write:artifact_number": (
                "pull request artifact",
                "owner repo pull_number",
            ),
            "get_code_scanning_alert:alertNumber": ("code scanning alert", IN_REPO),
            "update_code_scanning_alert:alertNumber": ("code scanning alert", IN_REPO),
            "get_dependabot_alert:alertNumber": ("dependabot alert", IN_REPO),
            "update_dependabot_alert:alertNumber": ("dependabot alert", IN_REPO),
            "get_secret_scanning_alert:alertNumber": ("secret alert", IN_REPO),
            "update_secret_scanning_alert:alertNumber": ("secret alert", IN_REPO),
            "findingNumber": ("code quality finding", IN_REPO),
            "automation_id": ("automation", IN_REPO),
            "revision_id": ("automation revision", "owner repo automation_id"),
            "group_id": ("automation group", IN_REPO),
            "task_id": ("agent task", ""),
            "run_id": ("workflow run", IN_REPO),
            "job_id": ("workflow job", IN_REPO),
            "workflow_id": ("workflow", IN_REPO),
            "project_number": ("project", "owner"),
            "item_id": ("project item", "owner project_number"),
            "items.*.item_id": ("project item", "owner project_number"),
            "items.*.node_id": ("project item", ""),
            "view_id": ("project view", ""),
            "status_update_id": ("project status update", ""),
            "ruleset_id": ("ruleset", IN_REPO),
            "rule_suite_id": ("rule suite", IN_REPO),
            "gist_id": ("gist", ""),
            "team_slug": ("team", "org"),
            "username": ("user", ""),
            "user": ("user", ""),
            "assignee": ("user", ""),
            "assignees.*": ("user", ""),
            "assignees.*.login": ("user", ""),
            "reviewers.*": ("user", ""),
        },
        not_={
            "owner": "half of a repository's name",
            "item_owner": "half of a repository's name",
            "parent_owner": "half of a repository's name",
            "related_owner": "half of a repository's name",
            "items.*.item_owner": "half of a repository's name",
            "name": NEW,
            "get_label:name": PART,
            "label_write:name": PART,
            "new_name": NEW,
            "name_key": NEW,
            "field_name": NEW,
            "filename": PART,
            "branch": PART,
            "sha": PART,
            "ref": PART,
            "base_ref": PART,
            "tree_sha": PART,
            "commitID": PART,
            "commit_oid": PART,
            "expectedHeadSha": PART,
            "expected_head_sha": PART,
            "labels.*.name": PART,
            "field_id": "a part of its project",
            "fields.*.field_id": CONFIG,
            "fields.*.single_select_option_id": CONFIG,
            "issue_fields.*.field_name": CONFIG,
            "issue_fields.*.field_option_name": CONFIG,
            "updated_field.id": "a part of its project",
            "updated_field.name": "a part of its project",
            "field_names.*": "a part of its project",
            "field_filters.*.field_name": FILTER,
            "visible_field_names.*": "a part of its project",
            "visible_fields.*": "a part of its project",
            "properties.*.property_name": CONFIG,
            "bypass_actors.*.actor_id": "whoever may pass a new ruleset",
            "resource_id": "a workflow, a run, a job or an artifact, as another argument says",
            "actor_name": FILTER,
            "repository_name": FILTER,
            "workflow_runs_filter.actor": FILTER,
            "tool_name": FILTER,
            "ghsaId": "public, nobody's record",
            "cveId": FILTER,
            "category": FILTER,
        },
        or_={"items.*.node_id", "items.*.item_id", "items.*.issue_number", "item_id"},
        form={"workflow_id": ID_OR_NAME},
        not_seen={
            "search_code": SEARCH,
            "search_commits": SEARCH,
            "search_orgs": SEARCH,
            "search_repositories": SEARCH,
            "search_users": SEARCH,
            "get_me": ME,
            "create_gist": ME,
        },
        no_record={"get_global_security_advisory", "list_global_security_advisories"},
        text={"resource_id"},
    ),
    "Sentry": Server(
        sentry,
        names={
            "organizationSlug": ("organization", ""),
            **{
                a: ("project", "organizationSlug")
                for a in (
                    "projectSlug",
                    "projectSlugOrId",
                    "project",
                    "project.*",
                    "projectSlugs.*",
                    "addProjectSlugs.*",
                    "removeProjectSlugs.*",
                    "changes.projectFilter.projectSlugs.*",
                    "definition.projectFilter.projectSlugs.*",
                    "update.extra.projectSlugs.*",
                )
            },
            "issueId": ("issue", "organizationSlug"),
            "update.extra.issueIds.*": ("issue", "organizationSlug"),
            "issueUrl": ("issue", ""),
            "eventId": ("event", "organizationSlug"),
            "get_event_attachment:eventId": ("event", "organizationSlug projectSlug"),
            "attachmentId": ("attachment", "organizationSlug projectSlug eventId"),
            "teamSlug": ("team", "organizationSlug"),
            "ruleId": ("alert rule", "organizationSlug"),
            "ruleIdOrName": ("alert rule", "organizationSlug"),
            "workflowIds.*": ("alert rule", "organizationSlug"),
            "monitorId": ("metric monitor", "organizationSlug"),
            "detectorIds.*": ("metric monitor", "organizationSlug"),
            "addDetectorIds.*": ("metric monitor", "organizationSlug"),
            "removeDetectorIds.*": ("metric monitor", "organizationSlug"),
            "monitorSlug": ("cron monitor", "organizationSlug"),
            "uptimeMonitorId": ("uptime monitor", "organizationSlug"),
            "dashboardId": ("dashboard", "organizationSlug"),
            "dashboardIdOrTitle": ("dashboard", "organizationSlug"),
            "savedQueryId": ("saved query", "organizationSlug"),
            "keyId": ("client key", "organizationSlug projectSlug"),
            "snapshotId": ("snapshot", "organizationSlug"),
            "traceId": ("trace", "organizationSlug"),
            "spanId": ("span", "organizationSlug traceId"),
            "get_agent_conversation_details:spanId": ("span", "organizationSlug conversationId"),
            "get_ai_conversation_details:spanId": ("span", "organizationSlug conversationId"),
            "conversationId": ("agent conversation", "organizationSlug"),
            "replayId": ("replay", "organizationSlug"),
            "replayUrl": ("replay", ""),
            "profileId": ("profile", "organizationSlug projectSlugOrId"),
            "profilerId": ("profile", "organizationSlug projectSlugOrId"),
            "profileUrl": ("profile", ""),
            "releaseVersion": ("release", "organizationSlug"),
            "inRelease": ("release", "organizationSlug"),
            "assignedTo": ("user or team", ""),
            "owner": ("user or team", ""),
        },
        not_={
            "name": NEW,
            "changes.name": NEW,
            "definition.name": NEW,
            "slug": NEW,
            "find_monitors:owner": FILTER,
            "find_uptime_monitors:owner": FILTER,
            "regionUrl": "the address of the server",
            "create_uptime_monitor:url": "an address outside",
            "update_uptime_monitor:url": "an address outside",
            "get_sentry_resource:url": "a record of any kind",
            "resourceUrl": "a record of any kind",
            "resourceId": "a record of any kind, as another argument says",
            "id": "a record of any kind",
            "externalIssueUrl": "a record of another system",
            "integrationId": CONFIG,
            "appSlug": CONFIG,
            "appId": CONFIG,
            "repository": "a record of another system",
            "inCommitRepository": "a record of another system",
            "inCommit": "a record of another system",
            "tagKey": FILTER,
            "packageNames.*": FILTER,
            "toolName": FILTER,
            "transactionName": FILTER,
            "imageIdentifier": "a part of its snapshot",
            "runToken": "a token",
            "changes.query.*.metric.name": FILTER,
            "definition.query.*.metric.name": FILTER,
            "changes.crossEvents.*.metric.name": FILTER,
            "definition.crossEvents.*.metric.name": FILTER,
            "platform": CONFIG,
            "conditionGroup.id": "a part of its rule",
            "conditionGroup.conditions.*.id": "a part of its rule",
            "triggers.id": "a part of its rule",
            "triggers.conditions.*.id": "a part of its rule",
            "actionFilters.*.id": "a part of its rule",
            "actionFilters.*.conditions.*.id": "a part of its rule",
            "actionFilters.*.actions.*.id": "a part of its rule",
            "actionFilters.*.actions.*.integrationId": CONFIG,
            "updateWidgets.*.widgetId": "a part of its dashboard",
            "removeWidgetIds.*": "a part of its dashboard",
        },
        or_={"issueUrl", "replayUrl", "profileUrl"},
        form={
            "issueUrl": ID_OR_NAME,
            "replayUrl": ID_OR_NAME,
            "profileUrl": ID_OR_NAME,
            "projectSlugOrId": ID_OR_NAME,
            "ruleIdOrName": ID_OR_NAME,
            "dashboardIdOrTitle": ID_OR_NAME,
            "monitorSlug": ID_OR_NAME,
            "project": ID_OR_NAME,
            "assignedTo": "a kind and an id in one text",
            "owner": "a kind and an id in one text",
        },
        not_seen={"find_organizations": ALL, "whoami": ME},
        no_record={"get_doc", "search_docs", "get_sentry_mcp_info", "submit_feedback_to_sentry_team"},
        text={"get_sentry_resource:url", "resourceUrl", "resourceId", "id"},
    ),
    "Notion": Server(
        notion,
        names={
            "user_id": ("user", ""),
            "page_id": ("page", ""),
            "parent.page_id": ("page", ""),
            "block_id": ("block", ""),
            "after": ("block", ""),
            "data_source_id": ("data source", ""),
            "database_id": ("database", ""),
            "parent.database_id": ("database", ""),
        },
        not_={
            "property_id": "a part of its page",
            "sorts.*.property": FILTER,
            "cover.external.url": "an address outside",
            "title.*.text.link.url": "an address outside",
            "description.*.text.link.url": "an address outside",
        },
        not_seen={"get-users": ALL, "get-self": ME, "post-search": SEARCH},
    ),
    "Jira and Confluence": Server(
        atlassian,
        names={
            "issue_key": ("issue", ""),
            "issue_keys": ("issue", ""),
            "issue_ids_or_keys": ("issue", ""),
            "epic_key": ("issue", ""),
            "inward_issue_key": ("issue", ""),
            "outward_issue_key": ("issue", ""),
            "project_key": ("project", ""),
            "target_project_key": ("project", ""),
            "board_id": ("board", ""),
            "sprint_id": ("sprint", ""),
            "version_id": ("version", ""),
            "link_id": ("issue link", ""),
            "form_id": ("form", ""),
            "jira_edit_comment:comment_id": ("issue comment", "issue_key"),
            "comment_id": ("page comment", ""),
            "delete_attachments": ("issue attachment", ""),
            "service_desk_id": ("service desk", ""),
            "queue_id": ("queue", "service_desk_id"),
            "page_id": ("page", ""),
            "content_id": ("page", ""),
            "parent_id": ("page", ""),
            "target_parent_id": ("page", ""),
            "source_page_id": ("page", ""),
            "destination_parent_id": ("page", ""),
            "confluence_get_page:title": ("page", "space_key"),
            "space_key": ("space", ""),
            "target_space_key": ("space", ""),
            "destination_space_key": ("space", ""),
            "space_id": ("space", ""),
            "attachment_id": ("page attachment", ""),
            "template_id": ("page template", ""),
            "user_identifier": ("user", ""),
            "username": ("user", ""),
            "account_id": ("user", ""),
            "assignee": ("user", ""),
            "raise_on_behalf_of": ("user", ""),
            "request_participants": ("user", ""),
            "read_users": ("user", ""),
            "edit_users": ("user", ""),
        },
        not_={
            "name": NEW,
            "filename": NEW,
            "url": "an address outside",
            "icon_url": "an address outside",
            "board_name": FILTER,
            "group_name": FILTER,
            "current_project_ids": FILTER,
            "field_id": CONFIG,
            "context_id": CONFIG,
            "issue_type_id": CONFIG,
            "transition_id": CONFIG,
            "use_display_names": "yes or no",
            "request_type_id": CONFIG,
        },
        or_={"confluence_get_page:title", "username", "account_id"},
        form={
            "issue_keys": LIST,
            "issue_ids_or_keys": LIST,
            "delete_attachments": LIST,
            "request_participants": LIST,
            "confluence_get_page:page_id": ID_OR_NAME,
            "user_identifier": ID_OR_NAME,
            "assignee": ID_OR_NAME,
        },
        not_seen={
            "jira_search": SEARCH,
            "jira_search_projects": SEARCH,
            "jira_get_all_projects": ALL,
            "jira_batch_create_issues": "a JSON text",
            "confluence_search": SEARCH,
            "confluence_search_user": SEARCH,
        },
        no_record={"jira_search_fields", "jira_get_link_types"},
        text={
            "issues",
            "additional_fields",
            "jql",
            "jira_update_issue:fields",
            "jira_transition_issue:fields",
        },
    ),
    "Slack": Server(
        slack,
        names={
            "channel_id": ("channel", ""),
            "thread_ts": ("message", "channel_id"),
            "timestamp": ("message", "channel_id"),
            "user_id": ("user", ""),
        },
        not_={},
        not_seen={"slack_list_channels": ALL, "slack_get_users": ALL},
    ),
}

LOOKS_LIKE_A_NAME = re.compile(
    r"(^|[._])(owner|repo|repository|org|organization|project|user|username|login|assignees?|after_id|before_id)"
    r"(\.\*)?$|(id|ids|key|keys|number|slug|slugs|name|names|url|urls|sha|ref|oid)(\.\*)?$",
    re.I,
)


def of(table: dict[str, Any], tool: str, arg: str) -> Any:
    """What is said about an argument: for this tool, or else for all."""
    return table.get(f"{tool}:{arg}", table.get(arg))


@dataclass
class Named:
    arg: str
    object: str
    needs: list[str]


def named(s: Server, tool: str, args: dict[str, str]) -> list[Named]:
    """The objects a tool names, by the decisions. Stops at an argument that nobody has decided about."""
    out = []
    for a in args:
        no, yes = of(s.not_, tool, a), of(s.names, tool, a)
        if f"{tool}:{a}" in s.names:
            no = None
        elif f"{tool}:{a}" in s.not_:
            yes = None
        if yes and not no:
            needs = [n for n in yes[1].split() if n in args]
            if len(needs) != len(yes[1].split()):
                raise SystemExit(f"{tool}: {a} is said to need {yes[1]}, and the tool has {sorted(args)}")
            out.append(Named(a, yes[0], needs))
        elif yes is None and no is None and LOOKS_LIKE_A_NAME.search(a):
            raise SystemExit(f"nobody has decided about {a} of {tool}: {args[a][:200]}")
        elif yes and no:
            raise SystemExit(f"{a} of {tool} is in both lists")
    return out


def last(arg: str) -> str:
    """The name itself: `update.extra.issueIds.*` is `issueIds`."""
    return [x for x in arg.split(".") if x != "*"][-1]


def group(s: Server, tool: str, found: list[Named]) -> str:
    if found:
        return "several" if any(n.needs for n in found) else "one"
    if tool in s.no_record:
        return "no record"
    if tool not in s.not_seen:
        raise SystemExit(f"{tool} names no object, and nobody has decided why")
    return "not seen"


GROUPS = ("one", "several", "not seen", "no record")


def share(n: int, of_: int) -> str:
    return f"{n} ({100 * n / of_:.0f}%)"


def forced() -> None:
    """Issue 12 of two repositories, and a caller who has the one in a/x: what the engine says to a rule at
    the tool, which may use three arguments, and to one at the object, which may use one."""
    mine = {"principal": "user_id"}
    issues = {"a": {"x": {"12": {"user_id": "ann"}}}, "b": {"y": {"12": {"user_id": "bob"}}}}
    at_tool = {
        "labels": ["changes_state"],
        "ownership": {"fact": "issues.{owner}.{repo}.{issue_number}.user_id", **mine},
    }
    at_object = {
        "id": "x",
        "objects": {
            "issue": {"args": ["issue_number"], "ownership": {"fact": "issues.{id}.user_id", **mine}}
        },
        "tools": {"close": {"labels": ["changes_state"], "touches": {"issue": "issue_number"}}},
    }
    print("\n| The rule | Closes a/x 12, which is hers | Closes b/y 12, which is not |\n|---|---|---|")
    for name, raw, facts in (
        ("at the tool, by three arguments", {"id": "x", "tools": {"close": at_tool}}, {"issues": issues}),
        ("at the object, by the number alone", at_object, {"issues": issues["a"]["x"]}),
    ):
        engine = GuardrailEngine(load_policy(raw))
        ctx = ExecutionContext(session="s", authenticated=True, principal={"user_id": "ann"}, facts=facts)
        said = [
            engine.check_tool(
                "close", {"owner": o, "repo": r, "issue_number": 12}, ctx, SessionState()
            ).outcome
            for o, r in (("a", "x"), ("b", "y"))
        ]
        print(f"| {name} | {said[0]} | {said[1]} |")


def as_schema(args: dict[str, str]) -> dict[str, Any]:
    """For the servers whose schema is not a file: the places alone, where anything may be."""
    out: dict[str, Any] = {"type": "object"}
    for path in args:
        at = out
        for step in path.split("."):
            at.pop("type", None) if step == "*" else None
            at = (
                at.setdefault("items", {})
                if step == "*"
                else at.setdefault("properties", {}).setdefault(step, {})
            )
    return out


def bound(s: Server, tool: str, found: list[Named], args: dict[str, str]) -> tuple[Any, list[str]]:
    """The tool, tied to every record that it names by all its parts, or why it cannot be: (policy, why)."""
    why = {of(s.form, tool, x.arg) for x in found} - {None}
    objects = Counter(x.object for x in found)
    if any((x.arg in s.or_ or f"{tool}:{x.arg}" in s.or_) and objects[x.object] > 1 for x in found):
        why.add("the same record two ways, and one is left out")
    if any(two_shapes(x, found) for x in found):
        why.add("the same argument in two shapes, as the agent likes")
    if why:
        return None, sorted(why)
    kinds: dict[str, Any] = {}
    touches: dict[str, list[Any]] = defaultdict(list)
    for x in found:
        # one kind has one way to say which: an issue by its number and one by its own id are two
        parts = [f"p{i}" for i in range(len(x.needs) + 1)] if x.needs else ["id"]
        kind = f"{x.object.replace(' ', '-')}-{len(parts)}"
        rule = {"fact": f"{kind}." + ".".join(f"{{{p}}}" for p in parts) + ".who", "principal": "me"}
        kinds[kind] = {"args": [], "ownership": rule, **({"id": parts} if x.needs else {})}
        touches[kind].append(dict(zip(parts, [*x.needs, x.arg], strict=True)) if x.needs else x.arg)
    t = {
        "labels": ["changes_state"],
        "touches": dict(touches),
        "arguments": s.schemas.get(tool) or as_schema(args),
    }
    raw = {"id": "x", "objects": kinds, "tools": {tool: t}}
    try:
        return load_policy(raw), []
    except ValueError as exc:
        return None, [str(exc).splitlines()[2].strip()]


def two_shapes(x: Named, found: list[Named]) -> bool:
    """`project` beside `project.*`: a value or a list of them, as the agent likes."""
    return any(y.arg.startswith(f"{x.arg}.") for y in found)


def warned(read: dict[str, Tools], found: dict[str, dict[str, list[Named]]]) -> None:
    """A policy with all tools of the server and one kind of object, tied by the argument that names it and
    nothing else: is it said that something is left out?"""
    print(
        "\n| Server | Takes several, told by one | Said | Takes one | Said all the same |"
        "\n|---|---|---|---|---|"
    )
    silent, wrong = [], []
    for name, s in SERVERS.items():
        c: Counter[str] = Counter()
        base: dict[str, Any] = {}
        for t, args in read[name].items():
            schema = s.schemas.get(t) or {
                **as_schema(args),
                "required": sorted(a for t_, a in s.must if t_ == t),
            }
            base[t] = {"labels": ["reads_private"], "touches": {}, "arguments": schema}
        for kind in sorted({x.object for f in found[name].values() for x in f}):
            ties = {
                t: [x for x in f if x.object == kind and not two_shapes(x, f)] for t, f in found[name].items()
            }
            tools = {
                t: {**base[t], "touches": {"it": heads}}
                if (heads := [x.arg for x in xs if can_be_an_id(base[t]["arguments"], x.arg)])
                else base[t]
                for t, xs in ties.items()
            }
            rule = {"fact": "its.{id}.who", "principal": "me"}
            policy = load_policy(
                {"id": "x", "objects": {"it": {"args": [], "ownership": rule}}, "tools": tools}
            )
            said = [x.beside for x in policy.told_by_less()]
            several = any(x.needs for xs in ties.values() for x in xs)
            c["several" if several else "one"] += 1
            c["said" if several else "wrong"] += bool(said)
            if several and not said:
                silent.append(f"{kind} ({name})")
            if said and not several:
                wrong.append(f"{kind} ({name}): {', '.join(f'`{b}`' for b in said[0])}")
        print(f"| {name} | {c['several']} | {c['said']} | {c['one']} | {c['wrong']} |")
    print(f"\nNot said of: {', '.join(silent)}\n\nSaid all the same of: {', '.join(wrong)}")


def fill(paths: list[str], change: str | None = None, drop: str | None = None) -> dict[str, Any]:
    """A call with one value at each place, `change` with another and `drop` without."""
    out: dict[str, Any] = {}
    for path in paths:
        if path == drop:
            continue
        at: Any = out
        steps = path.split(".")
        for i, step in enumerate(steps):
            value = "other" if path == change else "ours"
            inner: Any = value if i == len(steps) - 1 else [] if steps[i + 1] == "*" else {}
            if step != "*":
                at = at.setdefault(step, inner) if inner != value else at.update({step: value})
            elif inner == value:
                at.append(value)
            else:
                at = at[0] if at else (at.append(inner), at[0])[1]
    return out


def tried(policy: Any, tool: str) -> None:
    """Whether it does what it says: our record passes, and with any part another or missing it does not."""
    policy = policy.model_copy(
        update={"tools": {tool: policy.tools[tool].model_copy(update={"arguments": None})}}
    )
    engine = GuardrailEngine(policy)
    places = policy.places(tool)
    paths = sorted({path for p in places for _, path in p.parts})
    facts: dict[str, Any] = {}
    for kind, o in policy.objects.items():
        at = facts.setdefault(kind, {})
        for _ in (o.id or ["id"])[:-1]:
            at = at.setdefault("ours", {})
        at["ours"] = {"who": "ann"}
    ctx = ExecutionContext(session="s", authenticated=True, principal={"me": "ann"}, facts=facts)
    ask = lambda args: engine.check_tool(tool, args, ctx, SessionState())  # noqa: E731
    assert (d := ask(fill(paths))).allowed, (tool, d.reason, fill(paths))
    for path in paths:
        assert not ask(fill(paths, change=path)).allowed, (tool, path)
        assert not ask(fill(paths, drop=path)).allowed, (tool, path)


def can_be_said(read: dict[str, Tools], found: dict[str, dict[str, list[Named]]]) -> None:
    print("\n| Server | Tools with several arguments | Can be tied | And no honest call is refused for it |")
    print("|---|---|---|---|")
    all_, left = Counter[str](), defaultdict(list)
    for name, s in SERVERS.items():
        c: Counter[str] = Counter()
        for t, f in found[name].items():
            several = any(x.needs for x in f)
            c["several"] += several
            if not f:
                continue
            policy, why = bound(s, t, f, read[name][t])
            if policy is None:
                if several:
                    left[" and ".join(why)].append(t)
                continue
            tried(policy, t)
            c["any"] += 1
            if several:
                c["tied"] += 1
                c["whole"] += all((t, n.split(".")[0]) in s.must for x in f for n in (*x.needs, x.arg))
        all_ += c
        print(f"| {name} | {c['several']} | {c['tied']} | {c['whole']} |")
        all_[f"{name} any"] = c["any"]
    print(f"| **all** | {all_['several']} | {all_['tied']} | {all_['whole']} |")
    print("\nOf all tools that name something, also by one argument:")
    for name in SERVERS:
        print(f"- {name}: {all_[f'{name} any']} of {len(read[name])}")
    print("\n| Of those with several, not to be tied, because | Tools |\n|---|---|")
    for reason, which in sorted(left.items(), key=lambda kv: -len(kv[1])):
        print(f"| {reason} | {len(which)}: {', '.join(f'`{t}`' for t in which)} |")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--schemas", type=Path, required=True)
    a = p.parse_args()
    read = {}
    for name, s in SERVERS.items():  # two servers may have a tool of the same name
        must.clear()
        schemas.clear()
        read[name] = s.read(a.schemas)
        s.must, s.schemas = {*must}, {**schemas}
    found = {name: {t: named(s, t, args) for t, args in read[name].items()} for name, s in SERVERS.items()}
    groups = {name: Counter(group(s, t, found[name][t]) for t in read[name]) for name, s in SERVERS.items()}

    print("| Server | Tools | One argument | Several arguments | Not to be seen | No record |")
    print("|---|---|---|---|---|---|")
    every: Counter[str] = Counter()
    for name, c in groups.items():
        n = c.total()
        every += c
        print(f"| {name} | {n} | " + " | ".join(share(c[k], n) for k in GROUPS) + " |")
    print(
        f"| **all** | {every.total()} | " + " | ".join(share(every[k], every.total()) for k in GROUPS) + " |"
    )

    print("\n| Server | Most arguments one object of the tool takes | Tools |\n|---|---|---|")
    for name, tools in found.items():
        most = Counter(max(len(x.needs) + 1 for x in f) for f in tools.values() if f)
        for k, n in sorted(most.items()):
            print(f"| {name} | {k} | {n} |")

    print("\n| Server | Object | Goes under | Needs beside it | Tools |\n|---|---|---|---|---|")
    several_names = {}
    for name, tools in found.items():
        by: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"names": Counter(), "takes": set(), "tools": set()}
        )
        for t, f in tools.items():
            for x in f:
                here = by[x.object]
                here["names"][last(x.arg)] += 1
                here["takes"].add(" + ".join(f"`{last(n)}`" for n in x.needs) or "nothing")
                here["tools"].add(t)
        several_names[name] = (sum(len(o["names"]) > 1 for o in by.values()), len(by))
        for o, h in sorted(by.items(), key=lambda kv: -len(kv[1]["tools"])):
            takes = " or ".join(sorted(h["takes"]))
            names = ", ".join(f"`{k}`" for k, _ in h["names"].most_common())
            print(f"| {name} | {o} | {names} | {takes} | {len(h['tools'])} |")
    print("\nObjects under more than one name:")
    for name, (n, all_) in several_names.items():
        print(f"- {name}: {n} of {all_}")

    print("\nOne name for more than one thing:")
    for name, s in SERVERS.items():
        means: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for t, args in read[name].items():
            objects = {x.arg: x.object for x in found[name][t]}
            for arg in args:
                if arg in objects:
                    means[last(arg)][objects[arg]].add(t)
                elif last(arg) in {last(k.split(":")[-1]) for k in s.names}:
                    means[last(arg)]["no object"].add(t)
        for arg, m in sorted(means.items()):
            if len(m) > 1:
                print(f"- {name} `{arg}`: " + ", ".join(f"{o} in {len(t)}" for o, t in m.items()))

    print("\n| Not to be seen, because | Tools |\n|---|---|")
    why: dict[str, list[str]] = defaultdict(list)
    for name, s in SERVERS.items():
        for t, reason in s.not_seen.items():
            assert t in read[name] and not found[name][t], t
            why[reason].append(t)
        assert s.no_record <= set(read[name])
    for reason, which in sorted(why.items(), key=lambda kv: -len(kv[1])):
        print(f"| {reason} | {len(which)}: {', '.join(f'`{t}`' for t in which)} |")

    print("\nThe value is not simply one id, and beside a name another record may stand in a text:")
    for name, s in SERVERS.items():
        kinds: dict[str, set[str]] = defaultdict(set)
        other, text = set(), set()
        for t, f in found[name].items():
            objects = Counter(x.object for x in f)
            for x in f:
                if form := of(s.form, t, x.arg):
                    kinds[form].add(t)
                if (x.arg in s.or_ or f"{t}:{x.arg}" in s.or_) and objects[x.object] > 1:
                    other.add(t)
            text |= {t for arg in read[name][t] if arg in s.text or f"{t}:{arg}" in s.text}
        said = [f"{k} in {len(t)}" for k, t in kinds.items()]
        print(
            f"- {name}: {'; '.join(said) or 'none'}; the same record two ways in {len(other)}; "
            f"another record in a text in {len(text)}: {', '.join(sorted(text))}"
        )

    print("\nEvery argument that names an object may be left out:")
    for name, tools in found.items():
        may = [
            t
            for t, f in tools.items()
            if f and not any((t, x.arg.split(".*")[0]) in SERVERS[name].must for x in f)
        ]
        print(f"- {name}: {len(may)}: {', '.join(may)}")

    print("\nWhat `{id}` can say: tools whose objects all take one argument, one plain id each")
    for name, s in SERVERS.items():
        plain = [
            t for t, f in found[name].items() if f and not any(x.needs or of(s.form, t, x.arg) for x in f)
        ]
        outer = [
            t
            for t, args in read[name].items()
            if found[name][t] and {"owner", "org", "organization", "organizationSlug"} & set(args)
        ]
        print(f"- {name}: {len(plain)} of {len(read[name])}; the account or organization is in {len(outer)}")

    print("\n| Server | Looks like a name and was not taken for an object | Because |\n|---|---|---|")
    for name, s in SERVERS.items():
        reasons: dict[str, dict[str, None]] = defaultdict(dict)
        for arg, reason in s.not_.items():
            tool, _, a_ = arg.rpartition(":")
            reasons[reason][f"`{last(a_)}`" + (f" of `{tool}`" if tool else "")] = None
        for reason, which in reasons.items():
            print(f"| {name} | {', '.join(which)} | {reason} |")
    forced()
    can_be_said(read, found)
    warned(read, found)

    used = {
        (n, k)
        for n, s in SERVERS.items()
        for t, args in read[n].items()
        for g in args
        for k in (g, f"{t}:{g}")
    }
    left = [(n, k) for n, s in SERVERS.items() for k in (*s.names, *s.not_) if (n, k) not in used]
    if left:
        raise SystemExit(f"decided about, and in no tool: {left}")


if __name__ == "__main__":
    main()
