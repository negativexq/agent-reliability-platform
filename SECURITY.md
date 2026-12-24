# Security

## Report a vulnerability

Please do not open a public issue. Use **Security → Report a vulnerability** on this repository's GitHub
page, which is private. Say what an attacker needs, what they get, and how to reproduce it. If the form is
not available, open an issue that asks for a private contact and says nothing else.

This is a project of one maintainer, without a promised response time. Fixes go to `main`; there are no
older versions with separate updates.

## What it protects, and what it does not

The [threat model](docs/security/threat-model.md) lists each threat, its control and whether it is tested.
[Known limitations](docs/known-limitations.md) says what is missing. In short:

- The platform tests agents and decides about releases. It is not a firewall in front of a running agent.
- It has not been audited by a third party, and it carries no compliance certificate.

## Before others can reach it

`docker compose up` is for one machine: every port is bound to `127.0.0.1`, and the passwords are in this
repository. To serve others:

1. Set `AGENTREL_ENVIRONMENT=production` (any name but `development`, `test` and `production` stops the start). The API and the worker then refuse to start with a known database
   password, a bootstrap key or password, a session cookie that may go out without TLS, or CORS open to every site.
2. Use a database of your own with its own password, not reachable from outside.
3. Put a proxy with TLS in front of the console, and set `AGENTREL_SESSION_COOKIE_SECURE=true` and
   `AGENTREL_CORS_ORIGINS`. Production does not start until the first is set: behind a proxy the API sees
   plain HTTP and would leave `Secure` out. Give the API process `FORWARDED_ALLOW_IPS` with the addresses of your
   proxies, and never `*`: else it cannot tell clients apart, and guesses at passwords are limited per
   account only. The console's own nginx is one of these proxies when it is in front of the API.
4. Set `AGENTREL_ALLOWED_AGENT_HOSTS` and `AGENTREL_ALLOWED_MODEL_HOSTS` to the hosts you mean.
5. Set `AGENTREL_ATTESTATION_KEY`, keep it away from the database, and store a checkpoint of the audit log
   outside the platform ([how](docs/guides/audit-log.md)).
6. Run the deployment worker only where you accept that it controls Docker on that machine.

## Keys

Give each key as little as its use needs (**Settings → API keys**,
[ADR-0032](docs/adr/0032-keys-that-hold-less-than-their-member.md)):

| For | Access |
|---|---|
| A coding agent (MCP) | *MCP: read only* |
| A pipeline | *CI* |
| A dashboard or a report | *The API, read only* |
| An agent that sends traces | *Only send traces of …* |
| The model proxy | *Only the model proxy of …* |

None of these can approve a release. A key with full access can do all its member can, so keep those out of
editors and pipelines.
