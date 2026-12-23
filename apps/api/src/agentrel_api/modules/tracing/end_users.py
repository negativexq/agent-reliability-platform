"""Finding an end user whose id is stored masked.

An agent may use an e-mail address or a national id as its `user.id`. Such an id is masked before it
is stored, and then many people share one text: `[EMAIL]` is everybody with an address. An erasure
request could neither find its person nor be allowed to use that text.

With `AGENTREL_IDENTITY_KEY` the platform keeps a keyed hash (HMAC-SHA256) beside a masked id. The key
is not in the database: a national id has few enough values that a plain hash could be tried out."""

import hashlib
import hmac
from typing import Any

from agentrel_api.core.config import get_settings

USER_KEYS = ("user.id", "enduser.id")
USER_KEY = "agentrel.user_key"
MAX_ID = 200
# What masking leaves behind: `[EMAIL]`, `[RULE_NAME]`, `************1111`. POSIX and Python alike.
MASKED = r"\[[A-Z][A-Z0-9_]*\]|\*{4,}"


def reported(attributes: dict[str, Any]) -> str | None:
    """The end user's id as a span names it."""
    for k in USER_KEYS:
        v = attributes.get(k)
        if v is not None and str(v).strip():
            return str(v)[:MAX_ID]
    return None


def key_of(user_id: str) -> str | None:
    """The keyed hash of an id, or None without a key."""
    key = get_settings().identity_key
    if not key:
        return None
    return hmac.new(key.encode(), user_id[:MAX_ID].encode("utf-8", "replace"), hashlib.sha256).hexdigest()
