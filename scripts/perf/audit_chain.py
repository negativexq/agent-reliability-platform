"""What the audit log's hash chain (ADR-0033) notices when the log is changed in the database, and its cost.

    export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_audit_perf
    docker compose exec postgres createdb -U agentrel agentrel_audit_perf
    uv run alembic upgrade head
    uv run python scripts/perf/audit_chain.py --json scripts/perf/results/audit-chain.json

Each try changes a log of 1,000 entries at a random place, as someone with full access to the database
would (triggers off), and asks three checks: the chain alone, the chain with the platform's own signed
checkpoints, and with one checkpoint kept elsewhere. The change is rolled back after each try.

Refuses a database whose name does not end in `_perf`; drop it afterwards.
"""

import argparse
import json
import os
import random
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from demo_agent import machine
from sqlalchemy import text
from sqlalchemy.engine import make_url

INSERT = """INSERT INTO audit_events
    (id, workspace_id, actor, action, resource_type, resource_id, data, created_at)
    SELECT gen_random_uuid(), :ws, 'person-' || i % 20 || '@example.test', 'scenario_version.create',
        'scenario', gen_random_uuid()::text, jsonb_build_object('slug', 'case-' || i, 'digest', md5(i::text)),
        now() - interval '1 day' + i * interval '1 millisecond' FROM generate_series(1, :n) i"""
ANEW = """DO $$ DECLARE e audit_events; BEGIN
    DELETE FROM audit_chain WHERE workspace_id = '{ws}';
    FOR e IN SELECT * FROM audit_events WHERE workspace_id = '{ws}' ORDER BY created_at, id LOOP
        PERFORM agentrel_audit_append(e);
    END LOOP; END $$"""
AT = "(SELECT event_id FROM audit_chain WHERE workspace_id = '{ws}' AND seq = {n})"
FORGE = "UPDATE audit_events SET actor = 'nobody@example.test' WHERE id = " + AT  # noqa: S608
REMOVE = "DELETE FROM audit_events WHERE id = " + AT  # noqa: S608
CUT = (
    "DELETE FROM audit_events WHERE id IN "
    "(SELECT event_id FROM audit_chain WHERE workspace_id = '{ws}' AND seq > {n})",
    "DELETE FROM audit_chain WHERE workspace_id = '{ws}' AND seq > {n}",
)
UNSIGN = "DELETE FROM audit_checkpoints WHERE workspace_id = '{ws}'"
ATTACKS: dict[str, tuple[str, ...]] = {
    "an entry is changed": (FORGE,),
    "an entry is removed": (REMOVE,),
    "an entry is put in": (
        "INSERT INTO audit_events SELECT (jsonb_populate_record(e, jsonb_build_object('id', "  # noqa: S608
        "gen_random_uuid()))).* FROM audit_events e WHERE id = " + AT,
    ),
    "the end is cut off": CUT,
    "changed, and the chain computed anew": (FORGE, ANEW),
    "the same, and the platform's checkpoints deleted": (FORGE, ANEW, UNSIGN),
    "cut off, and the platform's checkpoints deleted": (*CUT, UNSIGN),
    "nothing": (),
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-n", type=int, default=100, help="tries per attack")
    parser.add_argument("--large", type=int, default=100_000, help="entries in the large log")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    url = os.environ.get("AGENTREL_DATABASE_URL", "")
    if not url or not (make_url(url).database or "").endswith("_perf"):
        raise SystemExit("set AGENTREL_DATABASE_URL to a database whose name ends in _perf")
    os.environ["AGENTREL_ATTESTATION_KEY"] = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # test vector

    from agentrel_api.core.db import get_engine, session_scope
    from agentrel_api.modules.audit import chain
    from agentrel_api.modules.releases import attestation
    from agentrel_guardrails import audit_chain as fmt
    from agentrel_guardrails.receipts import load_public_key

    engine = get_engine()
    keys = {k["key_id"]: load_public_key(k["public_key"]) for k in attestation.keys()}  # noqa: SIM118

    def workspace() -> UUID:
        ws = uuid4()
        with engine.begin() as c:
            c.execute(
                text("INSERT INTO workspaces (id, slug, name, created_at) VALUES (:i, :s, 'perf', now())"),
                {"i": ws, "s": f"audit-{ws.hex[:12]}"},
            )
        return ws

    def fill(ws: UUID, n: int) -> float:
        t = time.perf_counter()
        with engine.begin() as c:
            c.execute(text(INSERT), {"ws": ws, "n": n})
        return time.perf_counter() - t

    report: dict[str, Any] = {"machine": machine(), "tries": args.n}

    # ---- what is noticed
    def arm(name: str, statements: tuple[str, ...], seed: int) -> dict[str, Any]:
        ws = workspace()
        fill(ws, 1000)
        with session_scope() as db:
            made = chain.sign_head(db, ws)
            assert made is not None
            kept = made.envelope
        rng = random.Random(seed)  # noqa: S311
        noticed = {"chain": 0, "platform": 0, "kept": 0}
        for _ in range(args.n):
            with session_scope() as db:
                db.execute(text("SET LOCAL session_replication_role = replica"))
                n = rng.randint(2, 999)
                for s in statements:
                    db.execute(text(s.replace("{ws}", str(ws)).replace("{n}", str(n))))
                log = list(chain.entries(db, ws))
                noticed["chain"] += fmt.verify(log, [], {}, str(ws)).status == "broken"
                noticed["platform"] += chain.verify(db, ws).status == "broken"
                noticed["kept"] += fmt.verify(log, [kept], keys, str(ws)).status == "broken"
                db.rollback()
        print(json.dumps({"what": name, "noticed": noticed}), flush=True)
        return {"what": name, "noticed": noticed}

    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(arm, k, v, i) for i, (k, v) in enumerate(ATTACKS.items())]
        report["noticed"] = [j.result() for j in jobs]

    # ---- what a change costs: one audited transaction, with and without the chain
    def commits(writers: int, seconds: float) -> dict[str, Any]:
        ws, times, end = workspace(), [], time.perf_counter() + seconds

        def write() -> None:
            with engine.connect() as c:
                while time.perf_counter() < end:
                    t = time.perf_counter()
                    c.execute(text(INSERT), {"ws": ws, "n": 1})
                    c.commit()
                    times.append((time.perf_counter() - t) * 1000)

        threads = [threading.Thread(target=write) for _ in range(writers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        times.sort()
        return {
            "per_second": round(len(times) / seconds),
            "p50_ms": round(statistics.median(times), 2),
            "p95_ms": round(times[int(len(times) * 0.95)], 2),
        }

    cost: dict[str, list[dict[str, Any]]] = {}
    for _ in range(3):  # turn about, so a slow moment does not hit one side only
        for chained in (True, False):
            with engine.begin() as c:
                word = "ENABLE" if chained else "DISABLE"
                c.execute(text(f"ALTER TABLE audit_events {word} TRIGGER audit_events_chained"))
            for writers in (1, 8):
                label = f"{writers} writers, {'chained' if chained else 'not chained'}"
                cost.setdefault(label, []).append(commits(writers, 2))
    with engine.begin() as c:
        c.execute(text("ALTER TABLE audit_events ENABLE TRIGGER audit_events_chained"))
    report["commit"] = {
        k: {m: statistics.median(r[m] for r in v) for m in ("per_second", "p50_ms", "p95_ms")}
        for k, v in cost.items()
    }
    print(json.dumps(report["commit"]), flush=True)

    # ---- the check, on a large log
    report["check"] = []
    for n in (1_000, 10_000, args.large):
        ws = workspace()
        chained_in = fill(ws, n)
        times = []
        for _ in range(3):
            with session_scope() as db:
                t = time.perf_counter()
                assert chain.verify(db, ws).status == "intact"
                times.append(time.perf_counter() - t)
        with session_scope() as db:
            t = time.perf_counter()
            chain.head(db, ws)
            chain.latest_checkpoint(db, ws)
            state = (time.perf_counter() - t) * 1000
        report["check"].append(
            {
                "entries": n,
                "check_s": round(statistics.median(times), 3),
                "state_ms": round(state, 1),
                "insert_and_chain_s": round(chained_in, 2),
            }
        )
        print(json.dumps(report["check"][-1]), flush=True)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
