"""YAML that people write: scenarios, policies, mutants, faults."""

from typing import Any

import yaml

from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.text import unstorable


def load_yaml(source: str, what: str = "YAML", limit: int = 200_000) -> Any:
    """Parses with the safe loader (threat T10) and refuses what could not be stored. A few aliases
    can stand for millions of values; those are counted as if they were written out."""
    if len(source) > limit:
        raise ValidationFailed(f"{what} too large")
    try:
        data = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        raise ValidationFailed(f"invalid YAML: {exc}") from exc
    except (ValueError, RecursionError) as exc:  # a date that is none, thousands of levels
        raise ValidationFailed(f"invalid YAML: {str(exc)[:200]}") from exc
    if why := unstorable(data):
        raise ValidationFailed(f"{what}: {why}")
    return data
