"""Manifest adapter for environments the platform cannot reach (on-premise customers).

"Deploying" writes a digest-pinned deployment manifest (artifact, configuration reference,
release decision and evidence digest) to the manifest directory; the customer's operator
applies it with their own tooling. The platform cannot observe the result, so health is
`not_observable` and the deployment stays DEPLOYED. It never claims the agent is healthy.
"""

import json
import re
from pathlib import Path
from typing import Any

from agentrel_api.core.canonical import canonical_json, sha256_digest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import utcnow
from agentrel_api.modules.deployments.adapters.base import (
    DeployError,
    DeployRequest,
    DeployResult,
    HealthResult,
)
from agentrel_api.modules.deployments.targets import IMAGE_ID, ManifestTarget, env_values


def build_manifest(req: DeployRequest) -> dict[str, Any]:
    t = req.target
    assert isinstance(t, ManifestTarget)
    literal, secrets = env_values(t)
    ref = req.artifact.get("reference") or ""
    repo = ref.rsplit(":", 1)[0] if ref else ""
    if t.registry:
        repo = f"{t.registry.rstrip('/')}/{repo.rsplit('/', 1)[-1]}" if repo else t.registry
    return {
        "kind": "agentrel.deployment-manifest/v1",
        "deployment_id": req.deployment_id,
        "environment": req.environment,
        "agent": req.agent,
        "version": req.version,
        "image": f"{repo}@{req.artifact_digest}" if repo else req.artifact_digest,
        "artifact_digest": req.artifact_digest,
        "config_ref": req.config_ref,
        "env": literal,
        "secret_env": sorted(secrets),
        "release": req.release,
        "behavior": req.behavior,
        "attestation": req.attestation,
        "generated_at": utcnow().isoformat(),
        "note": "Apply with the customer's own tooling. Pin the image by digest, not by tag. "
        "Check the release first: agentrel attestation verify --manifest <this file> --key <public key>",
    }


class ManifestAdapter:
    name = "manifest"
    health_observable = False

    def __init__(self, root: str | None = None):
        self.root = Path(root or get_settings().deploy_manifest_dir)

    def verify_artifact(self, req: DeployRequest) -> dict[str, Any]:
        if not re.match(IMAGE_ID, req.artifact_digest):
            raise DeployError("artifact digest is not a content-addressed image id")
        t = req.target
        if not isinstance(t, ManifestTarget):
            raise DeployError("target is not a manifest target")
        labels = req.artifact.get("labels") or {}
        wanted = {**t.require_labels, "org.agentrel.version": req.version}
        wrong = sorted(k for k, v in wanted.items() if labels.get(k) != v)
        if wrong:
            raise DeployError(f"bound artifact labels do not match the target/version requirements: {wrong}")
        return {"image_id": req.artifact_digest}

    def deploy(self, req: DeployRequest) -> DeployResult:
        self.verify_artifact(req)
        manifest = build_manifest(req)
        folder = self.root / req.environment
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{req.deployment_id}.json"
        path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        return DeployResult(
            endpoint=None,
            details={
                "manifest_path": str(path),
                "manifest_digest": sha256_digest(json.loads(canonical_json(manifest))),
                "manifest": manifest,
            },
        )

    def health(
        self, req: DeployRequest, timeout_s: float | None = None, *, smoke: bool = True
    ) -> HealthResult:
        return HealthResult("not_observable", {"reason": "the platform cannot reach this environment"})
