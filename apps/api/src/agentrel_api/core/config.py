"""Runtime configuration. All values come from environment variables (prefix AGENTREL_)."""

from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTREL_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Comma separated host allowlist for agent / state endpoints (SSRF guard).
    # Entries: exact host ("localhost"), or suffix wildcard ("*.internal.example").
    allowed_agent_hosts: str = "localhost,127.0.0.1,demo-agent,demo-backend"
    # Separate allowlist for model provider endpoints (LLM judges, simulated users).
    allowed_model_hosts: str = "localhost,127.0.0.1,ollama,litellm,vllm"

    # Dev bootstrap: keys created by `seed` when present. Never set in production.
    bootstrap_admin_key: str | None = None
    bootstrap_reviewer_key: str | None = None
    # Dev bootstrap: console sign-in password `seed` sets for the demo admin. Never set in production.
    bootstrap_admin_password: str | None = None

    cors_origins: str = "http://localhost:5173"
    # Console sessions (ADR-0026): the cookie ends after this long without use, or this long
    # after sign-in, whichever comes first. `Secure` follows the request's scheme unless set, and
    # production needs it set.
    session_idle_minutes: int = Field(default=120, ge=5, le=24 * 60)
    session_max_hours: int = Field(default=12, ge=1, le=24 * 30)
    session_cookie_secure: bool | None = None
    max_request_bytes: int = 5 * 1024 * 1024
    max_import_items: int = 10_000
    max_repeats: int = 50
    max_executions_per_run: int = 5_000

    worker_concurrency: int = Field(default=4, ge=1, le=64)
    worker_poll_interval_s: float = 0.5
    # Online evaluation waits this long after a trace's spans arrive before checking it, so
    # spans sent in later batches are part of what is checked.
    online_eval_settle_s: float = 10
    # how long an incomplete production trace (missing parent or unended root) is waited for
    # before it is checked anyway, with absence checks INCONCLUSIVE
    online_eval_max_wait_s: float = 120
    # the failure rates of an agent version are compared at most once per this many seconds,
    # however many of its traces are checked; 0 compares after every check
    online_eval_compare_s: float = Field(default=10, ge=0)
    # how long an execution of a version with a declared tool gateway waits for the gateway's
    # closing receipt (ADR-0021); without it the tool checks stay `self_reported`
    receipt_wait_s: float = Field(default=10, ge=0, le=120)
    # a gap in a gateway's receipt chain opens a finding once it is this old: batches can
    # arrive out of order (ADR-0021 §4)
    receipt_gap_grace_s: float = Field(default=300, ge=0)
    # a gateway that has sent checkpoints and sends none for this long opens a finding; it
    # signs one a minute
    checkpoint_max_age_s: float = Field(default=300, ge=60)
    # a registered gateway that has never sent a checkpoint opens a finding after this
    # long: a day to set it up
    gateway_start_grace_s: float = Field(default=86_400, ge=0)
    # how long a try of the way around a gateway (`agentrel-gateway probe`, ADR-0045) counts as
    # evidence for `require_tested_boundary`: networks change without anybody trying again
    boundary_max_age_s: float = Field(default=7 * 86_400, ge=0)
    # a call signed as of unknown outcome that no reconcile receipt decides for this long opens
    # a finding: the gateway looks it up in the system of record every `reconcile_s` (30 s)
    # after `settle_s` (60 s), so a decision normally arrives within minutes
    unknown_outcome_grace_s: float = Field(default=900, ge=0)
    # the same for a call that the tool only accepted (202): a bank takes longer than a lost answer
    accepted_call_grace_s: float = Field(default=86_400, ge=0)
    job_lease_seconds: int = 60
    # Default attempts per background job. At least 3: worker_interruption faults kill a job up to
    # twice and rely on a third attempt to finish.
    job_max_attempts: int = Field(default=3, ge=3, le=10)

    # Finished jobs older than this are deleted by an hourly sweep. They are bookkeeping, not
    # evidence: what a job did is recorded on its run, delivery or deployment.
    job_retention_days: int = Field(default=30, ge=1, le=3650)

    # Hard ceilings for model usage (§17: no uncontrolled token usage).
    max_judge_calls_per_execution: int = 40
    # Ceiling on simulated-user turns. Scenarios may ask for fewer; the scenario schema already
    # rejects more than 30, so a higher value here would have no effect.
    max_simulation_turns: int = Field(default=30, ge=1, le=30)
    max_calibration_items: int = 1_000

    # Deployment targets (§28) are operator configuration, never API input. The worker is the
    # only process that talks to a deployment adapter (Docker CLI, manifest directory).
    deploy_targets_file: str = "infra/deploy-targets.yaml"
    docker_binary: str = "docker"
    # How often a serving deployment's health is checked after the deploy (0: only on request).
    deployment_health_minutes: int = Field(default=5, ge=0, le=1440)
    deploy_manifest_dir: str = "artifacts/deployments"

    # Signs release attestations (ADR-0025) and the audit log's checkpoints (ADR-0033). The key is the
    # base64 32-byte Ed25519 seed; without it neither is signed. Keys that signed earlier
    # stay listed as retired (`id=base64 public key`, comma separated), so what they signed still
    # verifies.
    attestation_key: str | None = None
    # Or an ed25519 key in the transit engine of HashiCorp Vault or OpenBao, which signs without giving the
    # key out (ADR-0042). The token itself, or a file the vault's agent keeps fresh.
    attestation_vault_url: str | None = None
    attestation_vault_key: str = "agentrel-release"
    attestation_vault_key_version: int = Field(default=1, ge=1)
    attestation_vault_mount: str = "transit"
    attestation_vault_namespace: str | None = None
    attestation_vault_token: str | None = None
    attestation_vault_token_file: str | None = None
    attestation_vault_ca_file: str | None = None  # PEM, when its certificate is of a CA of your own
    attestation_key_id: str = Field(default="agentrel-release-1", pattern=r"^[A-Za-z0-9._:/-]{1,128}$")
    attestation_retired_keys: str = ""
    # The secrets agents may name in their headers, e.g. "CS_AGENT_TOKEN,BILLING_AGENT_TOKEN". Empty: any
    # that no model provider or alert channel uses.
    agent_secrets: str = ""
    # Finds the traces of an end user whose id is masked before it is stored, for an erasure request:
    # any text of 16 characters or more, kept as a secret. Traces received without it cannot be found.
    identity_key: str | None = None
    # Who signs, as the attestation says it (an organization or deployment name, not a secret).
    attestation_verifier_id: str = "agentrel"

    # Alert delivery (ADR-0019). Webhook and Slack hosts must be on this allowlist.
    allowed_alert_hosts: str = "localhost,127.0.0.1,hooks.slack.com"
    alert_max_attempts: int = Field(default=6, ge=3, le=10)
    alert_timeout_s: float = 10
    # Messages for people (Slack, e-mail): after this many in a window, the rest of it is one message.
    # 0: never.
    alert_burst: int = Field(default=10, ge=0, le=1000)
    alert_burst_minutes: int = Field(default=10, ge=1, le=1440)
    # Base address of the console, for links in alerts and in MCP replies.
    console_url: str = "http://localhost:5173"
    # What one API key or console session may ask of the API, on each replica (0: no limit): so many a
    # minute (traces and receipts are not counted), and so many at once; the next ones wait their turn.
    api_requests_per_minute: int = Field(default=1200, ge=0)
    api_concurrent_requests: int = Field(default=4, ge=0)
    # MCP requests one API key may send per minute, on each API replica (0: no limit).
    mcp_requests_per_minute: int = Field(default=120, ge=0)
    # SMTP relay for e-mail channels: operator configuration, never API input.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = True
    smtp_from: str = "agentrel@localhost"

    @property
    def alert_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.allowed_alert_hosts.split(",") if h.strip()]

    @property
    def model_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.allowed_model_hosts.split(",") if h.strip()]

    @property
    def allowed_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.allowed_agent_hosts.split(",") if h.strip()]

    @field_validator("environment", mode="before")
    @classmethod
    def _environment(cls, v: object) -> object:
        # a name not on the list stops the start: `prod` would otherwise skip the production checks
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("identity_key")
    @classmethod
    def _identity_key(cls, v: str | None) -> str | None:
        if v and len(v) < 16:
            raise ValueError("needs 16 characters or more")
        return v or None

    @property
    def agent_secret_list(self) -> list[str]:
        return [s.strip() for s in self.agent_secrets.split(",") if s.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]


class UnsafeSettings(ValueError):
    pass


def check_production(s: Settings) -> None:
    """With `AGENTREL_ENVIRONMENT=production`, the API and the worker do not start on the values a
    development setup comes with: they are in a public repository."""
    if s.environment != "production":
        return
    wrong = []
    if urlsplit(s.database_url).password in ("agentrel", "postgres"):
        wrong.append("AGENTREL_DATABASE_URL has a password everyone knows")
    for name in ("bootstrap_admin_key", "bootstrap_reviewer_key", "bootstrap_admin_password"):
        if getattr(s, name):
            wrong.append(f"AGENTREL_{name.upper()} is set: it is for development")
    if s.session_cookie_secure is not True:
        # unset, `Secure` follows the request, which behind a proxy that ends TLS is always plain HTTP
        wrong.append(
            "AGENTREL_SESSION_COOKIE_SECURE is not true: the console's cookie could go out without TLS"
        )
    if "*" in s.cors_origin_list:
        wrong.append("AGENTREL_CORS_ORIGINS allows every site")
    if wrong:
        raise UnsafeSettings("not started, unsafe in production: " + "; ".join(wrong))


@lru_cache
def get_settings() -> Settings:
    return Settings()
