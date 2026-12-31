# How real MCP servers name the thing a call is about

For [ADR-0073](../adr/0073-rules-belong-to-the-object.md). [Plan](mcp-objects-plan.md), committed as `386383b` before anything was sorted or counted.

**In short:** on five public MCP servers with 377 tools, **221 tools (59%) name a record by several arguments**, such as `owner`, `repo` and `issue_number`. When this was counted, our `objects` took one argument with one id and could not say whose those are. **Now an object can have several parts, and 180 of the 221 can be tied to it** ([below](#what-can-be-said-now)). It depends on the server: 86% of GitHub's tools and 89% of Sentry's, 3% of Jira's and Confluence's, none of Notion's. A rule written at the tool can already use several arguments. So for GitHub and Sentry, moving the rule from the tool to the object would have meant losing it.

## What was read

2026-12-31, `scripts/perf/mcp_objects.py`. Tool schemas from the servers' repositories, at the commits named in the [plan](mcp-objects-plan.md#which-servers). No server was installed or started. Which argument names what was decided by hand, by an AI assistant (Claude), and **[every decision is below](#the-decisions)**.

These five were chosen because their schemas can be read. They are not a sample, and 59% is a number about them and not about MCP.

## How many arguments a record takes

| Server | Tools | One argument | **Several arguments** | Not to be seen | No record |
|---|---|---|---|---|---|
| GitHub | 158 | 13 (8%) | **136 (86%)** | 7 (4%) | 2 (1%) |
| Sentry | 89 | 4 (4%) | **79 (89%)** | 2 (2%) | 4 (4%) |
| Notion | 24 | 21 (88%) | **0** | 3 (12%) | 0 |
| Jira and Confluence | 98 | 87 (89%) | **3 (3%)** | 6 (6%) | 2 (2%) |
| Slack | 8 | 3 (38%) | **3 (38%)** | 2 (25%) | 0 |
| **all** | 377 | 128 (34%) | **221 (59%)** | 20 (5%) | 8 (2%) |

How many the longest one takes, for the tools that name something:

| Server | 1 | 2 | 3 | 4 |
|---|---|---|---|---|
| GitHub | 13 | 55 | 74 | 7 |
| Sentry | 4 | 72 | 6 | 1 |
| Jira and Confluence | 87 | 3 | | |
| Slack | 3 | 3 | | |
| Notion | 21 | | | |

Where ids are unique on the whole server, one is enough (`PROJ-123`, a page's id). Where they are counted inside something, they are not: there is an issue 12 in every repository.

## One thing, many names

25 of 81 objects go under more than one name on their own server. A few:

| Server | Object | Names |
|---|---|---|
| Jira and Confluence | user | 8: `user_identifier`, `assignee`, `username`, `account_id`, `raise_on_behalf_of`, `request_participants`, `read_users`, `edit_users` |
| Jira and Confluence | page | 7: `page_id`, `content_id`, `parent_id`, `title`, `target_parent_id`, `source_page_id`, `destination_parent_id` |
| GitHub | issue | 7: `issue_number`, `sub_issue_id`, `duplicate_of`, `parent_issue_number`, `after_id`, `before_id`, `related_issue_number` |
| Sentry | project | 6: `projectSlug`, `projectSlugOrId`, `project`, `projectSlugs`, `addProjectSlugs`, `removeProjectSlugs` |
| GitHub | pull request | 3: `pullNumber`, `pull_number`, `pull_request_number` |

`touches` can say this, since every tool names its own argument. But it is only as complete as whoever writes it: `duplicate_of` does not look like an issue, and neither does `after_id`. This is the `ref` of [our own test](forgotten-rule.md#where-it-does-not-help), and it is not made up.

**And one name is several things.** GitHub's `comment_id` is a comment on an issue in 6 tools and one on a review in 4. `alertNumber` is three kinds of alerts, and `threadID` a notification in one tool and a review thread in two. An argument in `args` may stand for one object only. So for the second one the check behind `touches: {}` cannot be used.

## Where nothing says what is touched

| Not to be seen, because | Tools |
|---|---|
| a search | 10: `search_code`, `search_commits`, `search_orgs`, `search_repositories`, `search_users`, `post-search`, `jira_search`, `jira_search_projects`, `confluence_search`, `confluence_search_user` |
| a list of everything | 5: `find_organizations`, `get-users`, `jira_get_all_projects`, `slack_list_channels`, `slack_get_users` |
| the user of the session | 4: `get_me`, `create_gist`, `whoami`, `get-self` |
| a JSON text | 1: `jira_batch_create_issues` |

That is 5%, fewer than the tenth to a third that we expected. But it is not all:

- **In 41 tools every argument that names something may be left out** (GitHub 19, Sentry 17, Jira and Confluence 5). `search_issues` takes `owner` and `repo`, and works without them. A tool bound with `touches` refuses such a call: nobody can say whose it is.
- **Seven tools may take a second record in a text**, beside one they name, such as Jira's `additional_fields` with `{"parent": "PROJ-123"}` or `jql`.
- **Six tools of Jira and Confluence take a list as one text**, `PROJ-1,PROJ-2`. `touches` reads a list and not a text with commas, and refuses the call. That is safe, and the honest call is refused as well.
- **In 38 tools of the five the value may be a name or an address instead of an id** (`dashboardIdOrTitle`, `issueUrl`, a page's id or its URL).

## What `{id}` can say

| Server | Tools whose records all take one argument with one plain id |
|---|---|
| Notion | 21 of 24 |
| Jira and Confluence | 76 of 98 |
| GitHub | 13 of 158 |
| Sentry | 4 of 89 |
| Slack | 3 of 8 |

**It can still ask about the account.** `owner` or `org` is an argument of 138 GitHub tools, and `organizationSlug` of 83 Sentry tools. One argument, one id: "only our own organization" can be said for most of both today. What cannot be said is whose the issue is, or which repository inside the organization.

**Binding by the number alone is worse than nothing.** Somebody who needs `objects` for GitHub may write `args: [issue_number]`, and it loads. Two repositories with an issue 12 each, and a caller who has the one in `a/x`:

| The rule | Closes `a/x` 12, which is hers | Closes `b/y` 12, which is not |
|---|---|---|
| at the tool, `issues.{owner}.{repo}.{issue_number}.user_id` | ALLOW | **BLOCK** |
| at the object, `issues.{id}.user_id` with the number | ALLOW | **ALLOW** |

The facts are ours here, filed the way each rule asks for them. That 12 is not a whole name cannot be known for certain, but it can be guessed from the schemas, and the gateway [warns of it now](#is-the-dangerous-one-noticed).

## What was expected, and what came out

| Expected | Came out |
|---|---|
| GitHub: most by several arguments | yes, 86% |
| Notion and Slack: one, except a Slack message | yes |
| Sentry: an organization goes with almost everything | yes, 83 of 89 |
| Two or three names for the same object on most servers | 25 of 81 objects have more than one, up to 8 |
| A tenth to a third of the tools do not show what they touch | **no, 5%**. With those that may leave it out, 16% |

Different from the plan:

- GitHub has 158 tools and not 166: eight files describe a variant of a tool or its answer.
- The counts of what may be left out, of lists in a text, of names that mean two things and of the account were not planned. They came up while the schemas were read.
- `search_issues` and `search_pull_requests` were first put under "a search". They have `owner` and `repo`, so by the plan's own rule they name a repository.

## What can be said now

An object can have parts since the same day ([ADR-0073](../adr/0073-rules-belong-to-the-object.md#an-object-of-several-parts)):

```yaml
objects:
  issue:
    id: [owner, repo, issue_number]        # what makes one issue; without it, one id as before
    args: [issue_number]
    ownership: {fact: "issues.{owner}.{repo}.{issue_number}.user_id"}
tools:
  close_issue: {touches: {issue: issue_number}}          # owner and repo are called that here too
  link_issue:
    touches:
      issue:
        - issue_number
        - {owner: related_owner, repo: related_repo, issue_number: related_issue_number}
```

Then the tools were gone through again. For each one the script writes a policy that ties it to **every** record it names, by all their parts, with the tool's own schema where the server has one as a file. It loads the policy and tries it: our own record passes, and with any one part changed or left out the call is refused.

| Server | Tools with several arguments | **Can be tied** | Of these, everything tied is required anyway |
|---|---|---|---|
| GitHub | 136 | **133** | 96 |
| Sentry | 79 | **42** | 19 |
| Jira and Confluence | 3 | **2** | 2 |
| Slack | 3 | **3** | 3 |
| Notion | 0 | | |
| **all** | 221 | **180 (81%)** | 120 |

**The last column matters.** In the other 60 tools something that is tied may be left out, such as the `assignee` of a new issue, and an honest call without it is refused. There the policy has to tie less: the issue and not the assignee.

**All tools that name something, by one argument or several:** GitHub 146 of 158, Sentry 46 of 89, Notion 21 of 24, Jira and Confluence 77 of 98, Slack 6 of 8.

The 41 that cannot be tied. The parts are not the reason for any of them:

| Because | Tools |
|---|---|
| an id, or a name or an address instead of it (`issueUrl`, `dashboardIdOrTitle`) | 33, all but two at Sentry |
| a kind and an id in one text (`team:42`) | 8, all at Sentry. In 2 of them the first reason holds as well |
| the same record two ways, and one is left out | 1: `projects_write` |
| the same argument in two shapes, a list of names or of objects | 1: `update_issue_assignees` |

Many of Sentry's tools take an issue by its id **or** its URL. A policy that ties the id refuses each call with the URL. That is safe, and nobody would use it.

### Is the dangerous one noticed?

A policy that ties an issue by its number alone loads, and it has to: in many systems the number is enough. The gateway warns if most tools that name such a record demand something else beside it that the policy says nothing about. To see how good that is, each kind of object was tied by its one argument, with all tools of its server in the policy:

| Server | Kinds that take several arguments | **Warned of** | Kinds that take one | Warned of all the same |
|---|---|---|---|---|
| GitHub | 25 | **22** | 10 | 1 |
| Sentry | 19 | **14** | 2 | 1 |
| Jira and Confluence | 3 | **2** | 14 | 3 |
| Slack | 1 | **1** | 2 | 0 |
| Notion | 0 | | 5 | 0 |
| **all** | 48 | **39** | 33 | 5 |

- **The first rule was "every tool demands it", and it was silent on GitHub's issues**, the very example. One tool of 158, `projects_write`, lets the repository be left out. With "most tools" it is 39 instead of 34, and 5 false ones instead of 3.
- **Not warned of:** project item, rule suite and ruleset (GitHub), event, issue, profile, release and replay (Sentry), page (Confluence). Their tools mostly let the other part be left out, so the schema does not say that it matters. **Sentry's issue is one of them.**
- **Warned of for nothing:** GitHub's user (`owner`, `repo`), Sentry's user or team (`organizationSlug`), Jira's form and attachment (`issue_key`), Confluence's comment (`body`).

The rule was chosen on these same servers, so elsewhere it may do worse. In a policy with few tools it is worse: with ten tools of GitHub picked at random, about nine of ten are warned of, and also about a quarter of the kinds for which one argument is enough.

**What is still not solved:** a search, a list in a text, a URL, a name that means two things.

## The decisions

Who disagrees with a line can change it in the script and count again. "Needs beside it" are the arguments without which the value does not mean one record. A list `x.*` and a field inside another argument stand here under their own name.

| Server | Object | Goes under | Needs beside it | Tools |
|---|---|---|---|---|
| GitHub | repository | `repo`, `parent_repo`, `item_repo`, `related_repo` | `item_owner` or `owner` or `parent_owner` or `related_owner` | 133 |
| GitHub | issue | `issue_number`, `sub_issue_id`, `duplicate_of`, `parent_issue_number`, `after_id`, `before_id`, `related_issue_number` | `item_owner` + `item_repo` or `owner` + `repo` or `parent_owner` + `parent_repo` or `related_owner` + `related_repo` or nothing | 27 |
| GitHub | pull request | `pullNumber`, `pull_number`, `pull_request_number` | `item_owner` + `item_repo` or `owner` + `repo` | 23 |
| GitHub | user | `assignees`, `reviewers`, `username`, `user`, `login`, `assignee` | nothing | 11 |
| GitHub | account | `org`, `owner`, `organization` | nothing | 11 |
| GitHub | automation | `automation_id` | `owner` + `repo` | 8 |
| GitHub | issue comment | `comment_id` | `owner` + `repo` | 6 |
| GitHub | review comment | `comment_id`, `commentId` | `owner` + `repo` | 5 |
| GitHub | enterprise | `enterprise` | nothing | 4 |
| GitHub | automation group | `group_id` | `owner` + `repo` | 3 |
| GitHub | discussion | `discussionNumber` | `owner` + `repo` | 3 |
| GitHub | notification | `notificationID`, `threadID` | nothing | 3 |
| GitHub | project | `project_number` | `owner` | 3 |
| GitHub | review thread | `threadID`, `threadId` | nothing | 3 |
| GitHub | reaction | `reaction_id` | `owner` + `repo` | 3 |
| GitHub | workflow run | `run_id` | `owner` + `repo` | 2 |
| GitHub | code scanning alert | `alertNumber` | `owner` + `repo` | 2 |
| GitHub | dependabot alert | `alertNumber` | `owner` + `repo` | 2 |
| GitHub | gist | `gist_id` | nothing | 2 |
| GitHub | secret alert | `alertNumber` | `owner` + `repo` | 2 |
| GitHub | review | `review_id` | `owner` + `repo` + `pullNumber` | 2 |
| GitHub | issue artifact | `artifact_number` | `owner` + `repo` + `issue_number` | 2 |
| GitHub | project item | `item_id`, `node_id` | `owner` + `project_number` or nothing | 2 |
| GitHub | project view | `view_id` | nothing | 2 |
| GitHub | pull request artifact | `artifact_number` | `owner` + `repo` + `pull_number` | 2 |
| GitHub | workflow | `workflow_id` | `owner` + `repo` | 1 |
| GitHub | discussion comment | `commentNodeID` | nothing | 1 |
| GitHub | automation revision | `revision_id` | `owner` + `repo` + `automation_id` | 1 |
| GitHub | code quality finding | `findingNumber` | `owner` + `repo` | 1 |
| GitHub | agent task | `task_id` | nothing | 1 |
| GitHub | workflow job | `job_id` | `owner` + `repo` | 1 |
| GitHub | team | `team_slug` | `org` | 1 |
| GitHub | project status update | `status_update_id` | nothing | 1 |
| GitHub | rule suite | `rule_suite_id` | `owner` + `repo` | 1 |
| GitHub | ruleset | `ruleset_id` | `owner` + `repo` | 1 |
| Sentry | organization | `organizationSlug` | nothing | 83 |
| Sentry | project | `projectSlug`, `project`, `projectSlugs`, `projectSlugOrId`, `addProjectSlugs`, `removeProjectSlugs` | `organizationSlug` | 54 |
| Sentry | issue | `issueId`, `issueUrl`, `issueIds` | `organizationSlug` or nothing | 16 |
| Sentry | user or team | `owner`, `assignedTo` | nothing | 8 |
| Sentry | alert rule | `workflowIds`, `ruleIdOrName`, `ruleId` | `organizationSlug` | 6 |
| Sentry | metric monitor | `monitorId`, `detectorIds`, `addDetectorIds`, `removeDetectorIds` | `organizationSlug` | 5 |
| Sentry | span | `spanId` | `organizationSlug` + `conversationId` or `organizationSlug` + `traceId` | 4 |
| Sentry | event | `eventId` | `organizationSlug` or `organizationSlug` + `projectSlug` | 4 |
| Sentry | team | `teamSlug` | `organizationSlug` | 3 |
| Sentry | snapshot | `snapshotId` | `organizationSlug` | 3 |
| Sentry | dashboard | `dashboardIdOrTitle`, `dashboardId` | `organizationSlug` | 3 |
| Sentry | uptime monitor | `uptimeMonitorId` | `organizationSlug` | 3 |
| Sentry | cron monitor | `monitorSlug` | `organizationSlug` | 2 |
| Sentry | agent conversation | `conversationId` | `organizationSlug` | 2 |
| Sentry | saved query | `savedQueryId` | `organizationSlug` | 2 |
| Sentry | profile | `profileUrl`, `profileId`, `profilerId` | `organizationSlug` + `projectSlugOrId` or nothing | 2 |
| Sentry | release | `releaseVersion`, `inRelease` | `organizationSlug` | 2 |
| Sentry | trace | `traceId` | `organizationSlug` | 2 |
| Sentry | attachment | `attachmentId` | `organizationSlug` + `projectSlug` + `eventId` | 1 |
| Sentry | replay | `replayUrl`, `replayId` | `organizationSlug` or nothing | 1 |
| Sentry | client key | `keyId` | `organizationSlug` + `projectSlug` | 1 |
| Notion | page | `page_id` | nothing | 9 |
| Notion | block | `block_id`, `after` | nothing | 6 |
| Notion | data source | `data_source_id` | nothing | 4 |
| Notion | database | `database_id` | nothing | 3 |
| Notion | user | `user_id` | nothing | 1 |
| Jira and Confluence | issue | `issue_key`, `issue_keys`, `issue_ids_or_keys`, `epic_key`, `inward_issue_key`, `outward_issue_key` | nothing | 30 |
| Jira and Confluence | page | `page_id`, `content_id`, `parent_id`, `title`, `target_parent_id`, `source_page_id`, `destination_parent_id` | `space_key` or nothing | 26 |
| Jira and Confluence | project | `project_key`, `target_project_key` | nothing | 16 |
| Jira and Confluence | user | `user_identifier`, `assignee`, `username`, `account_id`, `raise_on_behalf_of`, `request_participants`, `read_users`, `edit_users` | nothing | 8 |
| Jira and Confluence | space | `space_key`, `target_space_key`, `destination_space_key`, `space_id` | nothing | 8 |
| Jira and Confluence | service desk | `service_desk_id` | nothing | 5 |
| Jira and Confluence | board | `board_id` | nothing | 3 |
| Jira and Confluence | sprint | `sprint_id` | nothing | 3 |
| Jira and Confluence | form | `form_id` | nothing | 2 |
| Jira and Confluence | page attachment | `attachment_id` | nothing | 2 |
| Jira and Confluence | page template | `template_id` | nothing | 2 |
| Jira and Confluence | issue attachment | `delete_attachments` | nothing | 1 |
| Jira and Confluence | issue comment | `comment_id` | `issue_key` | 1 |
| Jira and Confluence | issue link | `link_id` | nothing | 1 |
| Jira and Confluence | queue | `queue_id` | `service_desk_id` | 1 |
| Jira and Confluence | version | `version_id` | nothing | 1 |
| Jira and Confluence | page comment | `comment_id` | nothing | 1 |
| Slack | channel | `channel_id` | nothing | 5 |
| Slack | message | `thread_ts`, `timestamp` | `channel_id` | 3 |
| Slack | user | `user_id` | nothing | 1 |

An argument that looks like a name and was not taken for an object:

| Server | Looks like a name and was not taken for an object | Because |
|---|---|---|
| GitHub | `owner`, `item_owner`, `parent_owner`, `related_owner` | half of a repository's name |
| GitHub | `name`, `new_name`, `name_key`, `field_name` | a new name for something |
| GitHub | `name` of `get_label`, `name` of `label_write`, `filename`, `branch`, `sha`, `ref`, `base_ref`, `tree_sha`, `commitID`, `commit_oid`, `expectedHeadSha`, `expected_head_sha`, `name` | a part of its repository, and has the owner that has |
| GitHub | `field_id`, `id`, `name`, `field_names`, `visible_field_names`, `visible_fields` | a part of its project |
| GitHub | `field_id`, `single_select_option_id`, `field_name`, `field_option_name`, `property_name` | how the server is set up, nobody's record |
| GitHub | `field_name`, `actor_name`, `repository_name`, `actor`, `tool_name`, `cveId`, `category` | narrows a list |
| GitHub | `actor_id` | whoever may pass a new ruleset |
| GitHub | `resource_id` | a workflow, a run, a job or an artifact, as another argument says |
| GitHub | `ghsaId` | public, nobody's record |
| Sentry | `name`, `slug` | a new name for something |
| Sentry | `owner` of `find_monitors`, `owner` of `find_uptime_monitors`, `tagKey`, `packageNames`, `toolName`, `transactionName`, `name` | narrows a list |
| Sentry | `regionUrl` | the address of the server |
| Sentry | `url` of `create_uptime_monitor`, `url` of `update_uptime_monitor` | an address outside |
| Sentry | `url` of `get_sentry_resource`, `resourceUrl`, `id` | a record of any kind |
| Sentry | `resourceId` | a record of any kind, as another argument says |
| Sentry | `externalIssueUrl`, `repository`, `inCommitRepository`, `inCommit` | a record of another system |
| Sentry | `integrationId`, `appSlug`, `appId`, `platform` | how the server is set up, nobody's record |
| Sentry | `imageIdentifier` | a part of its snapshot |
| Sentry | `runToken` | a token |
| Sentry | `id` | a part of its rule |
| Sentry | `widgetId`, `removeWidgetIds` | a part of its dashboard |
| Notion | `property_id` | a part of its page |
| Notion | `property` | narrows a list |
| Notion | `url` | an address outside |
| Jira and Confluence | `name`, `filename` | a new name for something |
| Jira and Confluence | `url`, `icon_url` | an address outside |
| Jira and Confluence | `board_name`, `group_name`, `current_project_ids` | narrows a list |
| Jira and Confluence | `field_id`, `context_id`, `issue_type_id`, `transition_id`, `request_type_id` | how the server is set up, nobody's record |
| Jira and Confluence | `use_display_names` | yes or no |

## Again

```bash
mkdir -p ~/mcp-schemas/{github,sentry,notion,atlassian} && cd ~/mcp-schemas
raw=https://raw.githubusercontent.com
c=abadc771cdadacb4de16dc59dd8faf748ee82ab6
curl -sfL https://codeload.github.com/github/github-mcp-server/tar.gz/$c | tar -xzf - -C github --strip-components=4 "github-mcp-server-$c/pkg/github/__toolsnaps__"
curl -sf -o sentry/toolDefinitions.json $raw/getsentry/sentry-mcp/1932f23a9ae973a062a5be78f19c0f3d147c4422/packages/mcp-core/src/toolDefinitions.json
curl -sf -o notion/openapi.json $raw/makenotion/notion-mcp-server/9508ae7c1b19baff04e247d864cf82cf42e53072/scripts/notion-openapi.json
for f in jira confluence; do curl -sf -o atlassian/$f.py $raw/sooperset/mcp-atlassian/d9335e94ef26ff8f0dda35ef318a0b5888b9cf6f/src/mcp_atlassian/servers/$f.py; done
```

```bash
uv run python scripts/perf/mcp_objects.py --schemas ~/mcp-schemas
```
