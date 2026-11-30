"""Authentication must not hold a database connection, and must not write on every request.

A request that keeps a connection checked out between the auth dependency (one pool thread) and
its handler (another) can deadlock the server under load: see `authenticate` in core/auth.py.
"""

from datetime import timedelta

from sqlalchemy import select, update

from tests.conftest import ADMIN


def _last_used(s):
    from agentrel_api.core.auth import hash_key
    from agentrel_api.modules.identity.models import ApiKey

    return s.scalar(select(ApiKey.last_used_at).where(ApiKey.key_hash == hash_key(ADMIN)))


def test_authenticate_ends_its_transaction(db):
    from agentrel_api.core.auth import authenticate
    from agentrel_api.core.db import new_session

    with new_session() as s:
        authenticate(s, ADMIN)  # first use: writes last_used_at
        assert not s.in_transaction()
        authenticate(s, ADMIN)  # within the resolution: read only
        assert not s.in_transaction()


def test_last_used_is_written_at_most_once_per_resolution(db):
    from agentrel_api.core.auth import LAST_USED_RESOLUTION, authenticate, hash_key
    from agentrel_api.core.db import new_session, utcnow
    from agentrel_api.modules.identity.models import ApiKey

    with new_session() as s:
        authenticate(s, ADMIN)
        first = _last_used(s)
        s.rollback()
        authenticate(s, ADMIN)
        assert _last_used(s) == first  # not rewritten seconds later
        s.rollback()

        stale = utcnow() - LAST_USED_RESOLUTION - timedelta(seconds=1)
        s.execute(update(ApiKey).where(ApiKey.key_hash == hash_key(ADMIN)).values(last_used_at=stale))
        s.commit()
        authenticate(s, ADMIN)
        assert _last_used(s) > stale
