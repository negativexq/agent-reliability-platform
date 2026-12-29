"""How often `variation` blames the words, when they do nothing and when they do (ADR-0057).

Made-up tries with a known truth, no model and no database. `uv run python scripts/perf/rewordings.py`
takes under a minute and prints a table; nothing is written.
"""

import random
import time
from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace

from agentrel_api.modules.evaluations import variation as v

RUNS = 300
RARE = 0.05  # below this the console says that the words matter


def run(rng: random.Random, scenarios: int, wordings: int, repeat: int, hard: float) -> list[SimpleNamespace]:
    """Every scenario passes with a chance of its own, 80 to 100%. In one of its wordings the chance is
    lower by `hard`."""
    out = []
    for s in range(scenarios):
        usual, odd = rng.uniform(0.8, 1), rng.randrange(1, wordings)
        for w in range(wordings):
            for r in range(repeat):
                passed = rng.random() < usual - (hard if w == odd else 0)
                out.append(
                    SimpleNamespace(
                        case_key=str(s),
                        repeat_index=r,
                        status="passed" if passed else "failed",
                        case_snapshot={"wording": f"w{w}"} if w else {},
                        trace_id=None,
                    )
                )
    return out


def blamed(scenarios: int, wordings: int, repeat: int, hard: float) -> float:
    rng = random.Random(f"{scenarios} {wordings} {repeat} {hard}")  # noqa: S311 - made-up tries
    n = 0
    for _ in range(RUNS):
        found, _ = v.variation(run(rng, scenarios, wordings, repeat, hard), {}, {}, {})
        chance = found["rewordings"]["verdict"]["chance"]
        n += chance is not None and chance < RARE
    return n / RUNS


if __name__ == "__main__":
    started = time.perf_counter()
    print("share of runs in which the words are blamed, as written and in 3 other wordings")
    print("scenarios  repeat  words do nothing  one wording 30 points worse  60 points worse")
    shapes = [(scenarios, repeat) for scenarios in (1, 5, 10) for repeat in (2, 3, 5)]
    with ProcessPoolExecutor(4) as pool:
        cells = {(s, r, h): pool.submit(blamed, s, 4, r, h) for s, r in shapes for h in (0.0, 0.3, 0.6)}
        for scenarios, repeat in shapes:
            row = [cells[scenarios, repeat, h].result() for h in (0.0, 0.3, 0.6)]
            print(f"{scenarios:9}  {repeat:6}  {row[0]:16.0%}  {row[1]:27.0%}  {row[2]:15.0%}", flush=True)
    print(f"{time.perf_counter() - started:.0f} s")
