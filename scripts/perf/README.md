# Performance runs

A throwaway database filled with a large synthetic workspace, and a script that times the
console's API endpoints against it. Nothing here touches the dev database: both scripts refuse
any database whose name does not end in `_perf`.

```bash
export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_perf
export AGENTREL_BOOTSTRAP_ADMIN_KEY=ar_perf_admin_key_0000000000000000000000000000000  # local-only test key
docker compose exec postgres createdb -U agentrel agentrel_perf
uv run alembic upgrade head
uv run python -c "from agentrel_api.seed import seed; seed()"
uv run python scripts/perf/seed.py --scale 1     # ~1.5M rows in about 30 seconds
uv run python scripts/perf/bench.py              # p50/p95, SQL queries and size per endpoint
```

To start over, drop the database (`dropdb agentrel_perf`) and run the steps again.
