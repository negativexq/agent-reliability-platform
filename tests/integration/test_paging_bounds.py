"""A negative paging position is refused as bad input on every list, never reaching the database
(where PostgreSQL rejects it and the request would fail with a 500)."""

import uuid

import pytest
from agentrel_cli.client import ApiError

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "path",
    [
        "/traces",
        "/evaluation-runs",
        "/audit-events",
        f"/dataset-versions/{uuid.uuid4()}/items",
        f"/traces/{'0' * 32}",
    ],
)
def test_a_negative_offset_is_refused(api, path):
    with pytest.raises(ApiError) as e:
        api.get(path, params={"offset": -1})
    assert e.value.status in (400, 422)
