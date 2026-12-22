# An audit log that shows changes

What the audit log's hash chain notices when someone changes the database, and what it costs. How to use
it: [the audit log](../guides/audit-log.md). The decision:
[ADR-0033](../adr/0033-an-audit-log-that-shows-changes.md).

## The question

A release was approved, and the log says by whom. Half a year later something went wrong, and that entry
matters. How do you know it still says what it said then? The database refuses to change it, but the
database is run by people, and passwords leak.

## Where the idea comes from

[Crosby and Wallach](https://static.usenix.org/events/sec09/tech/slides/crosby.pdf) (USENIX Security 2009)
start from a logger that is not trusted: it writes the log and signs it. Their conclusion is that such a
log is only worth something when others check it often. They also point out what a simple chain costs:
checking takes as long as the log is.

[Certificate Transparency](https://www.rfc-editor.org/rfc/rfc9162.html) applies this to the web's
certificates: logs that anyone can audit, with signed heads. Its known hole is a log that shows different
people different versions, and the
[proposed answer](https://datatracker.ietf.org/doc/html/draft-ietf-trans-gossip) is that the readers
compare what they got. Our version of it is small: keep a signed checkpoint somewhere the log's keeper
cannot reach.

For AI systems, the EU AI Act asks that high-risk ones
[record events automatically](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-12). It does not
say that the records must show changes. We find a record that can be changed in silence a poor one.

## Principles

1. **Not impossible, but visible.** Someone always holds the database. We claim no more than that a change
   shows.
2. **The one being checked does not check.** The text of every entry can be fetched, and the hashes
   computed elsewhere.
3. **A signature beside the log protects little.** The copy kept elsewhere does.
4. **No entry without the chain.** The database links it in the same transaction, or nothing is saved.
5. **Not checked is not intact.**

## What we measured

`scripts/perf/audit_chain.py`, 2026-12-22, on a laptop with PostgreSQL 17 in Docker. 100 tries per row,
each on a log of 1,000 entries at a random place, with the triggers switched off as a database
administrator could. Raw numbers: [audit-chain.json](../../scripts/perf/results/audit-chain.json).

| What was done in the database | The exported log, no signature | The platform's check | The exported log and a checkpoint kept elsewhere |
|---|---|---|---|
| An entry is changed | 100 | 100 | 100 |
| An entry is removed | 100 | 100 | 100 |
| An entry is put in | 0 | 100 | 0 |
| The end is cut off | 0 | 100 | 100 |
| Changed, and the whole chain computed anew | 0 | 100 | 100 |
| The same, and the platform's checkpoints deleted | **0** | **0** | **100** |
| Cut off, and the platform's checkpoints deleted | **0** | **0** | **100** |
| Nothing | 0 | 0 | 0 |

What it says:

- **A chain alone stops the careless.** Whoever knows about it computes it anew, and it fits again. We
  measured this because "we have a hash chain" is often where the story ends.
- **The signature stops the careful, as long as a copy is out of reach.** The last two attacks leave no
  trace on the platform. Only the kept checkpoint noticed them.
- **An entry put in does not reach the exported log.** It has no place in the chain, so the export leaves
  it out: the log you take along is right, but only the platform's check tells you that someone tried.
- **No false alarm** in 100 checks of an untouched log.

These numbers are not luck in either direction. A hash fits or it does not; the tries test the path from
the database to the verdict.

**Cost.** One audited change takes 1.05 ms instead of 0.89 ms. With eight writers at once in one
workspace it is 4.4 ms instead of 2.4 ms, and 1,586 changes a second instead of 2,699, since they are
committed one after another. An audited change is a person or a pipeline doing something, so this is far
from any limit we know.

| Entries | A full check |
|---|---|
| 1,000 | 0.02 s |
| 10,000 | 0.11 s |
| 100,000 | 1.6 s |

## What it does not show

- **Changes within the last hour**, between two signatures, when the chain is computed anew.
- **What happened before the update** that brought the chain. Old entries were chained as they were.
- **Changes elsewhere.** Runs, results and releases are not in the chain. Signed release decisions have a
  signature of their own.
- **A forger who also has the signing key.** Keep it away from the database.
- **Something that was never logged.**
