from typing import Any

from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.logging import correlation_id
from agentrel_api.modules.audit.models import AuditEvent


def record(
    db: Session,
    principal: Principal | None,
    action: str,
    resource_type: str,
    resource_id: Any,
    *,
    workspace_id: Any = None,
    resource_version: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Adds an audit event to the caller's transaction (committed with the change itself). A change
    made with an API key names the key, and says when it came through MCP or a pipeline: the member
    it belongs to may not have made it."""
    how: dict[str, Any] = {}
    if principal and (principal.via_mcp or principal.use == "ci"):
        how["via"] = "mcp" if principal.via_mcp else "ci"
    if principal and principal.api_key_id and not principal.session_id:
        how["api_key_id"] = str(principal.api_key_id)
    db.add(
        AuditEvent(
            workspace_id=workspace_id or principal.workspace_id,  # type: ignore[union-attr]
            actor=principal.email if principal else "system",
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id),
            resource_version=resource_version,
            correlation_id=correlation_id.get(),
            data={**(data or {}), **how},
        )
    )
