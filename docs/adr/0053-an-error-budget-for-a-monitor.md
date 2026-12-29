# ADR-0053: An error budget for a monitor

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0017, ADR-0019

## Context

A monitor compared: this version with the one before it, these traces with the ones before them. That finds what became worse. An
agent that failed one trace in ten from its first day was never worse than before, so nothing was said.

"How many failures are too many" is a decision of the people who run the agent. Site reliability engineering has a form for it: a
[service level objective](https://sre.google/workbook/implementing-slos/) says which share must be good, and the rest is the *error
budget*. With 5% allowed and 1,000 traces a month, 50 may fail. The question for an alert is then not "did something fail" but "how
fast is the budget being used".

## Decision

A monitor can have `max_failure_rate`, from 0.1% to 50%; without it nothing changes. The windows are those of
[Google's SRE workbook](https://sre.google/workbook/alerting-on-slos/), and the last row is added here:

| Finding | Over | And also over | More than |
|---|---|---|---|
| `fast`, high | 1 hour | 5 minutes | 14.4 times the allowed rate |
| `fast`, high | 6 hours | 30 minutes | 6 times |
| `slow`, medium | 3 days | 6 hours | the allowed rate |
| `slow`, medium | 30 days | 6 hours | the allowed rate |

The short window closes the question soon after the problem is over. The workbook warns that all this misfires with little traffic, and
an agent has little: ten conversations a day are many for some. So two conditions were added.

- **The lower end of the 95% interval is above the limit**, and not only the rate.
- **At least 5 traces failed.** The rules are asked after every trace. Asked a thousand times, a 95% interval is wrong more than once.

The number 5 was measured. Simulated months of an agent that is allowed 5%; the share of months in which something was told:

| Traces a day | Failures needed | Fails 1% (fine) | Fails 2% (fine) | Fails 3% (fine) | Fails 10% (too many) | Everything fails for a day: told after |
|---|---|---|---|---|---|---|
| 10 | 1 | 3.8% | 11.6% | 27.0% | 99.6% | 5.6 h |
| 10 | **5** | 0% | 1.2% | 7.5% | 98.4% | 10.1 h (in 97% of months) |
| 10 | 10 | 0% | 0% | 0.6% | 96.9% | 18.4 h (in 61%) |
| 100 | 1 | 3.4% | 6.1% | 11.8% | 100% | 1.2 h |
| 100 | **5** | 0% | 0.2% | 1.9% | 100% | 1.2 h |
| 1,000 | 1 | 2.1% | 3.8% | 9.2% | 100% | 0.7 h |
| 1,000 | **5** | 0% | 0% | 1.2% | 100% | 0.7 h |

800 months per row (240 with 1,000 traces a day). Five failures cost no time from 100 traces a day on.

What follows from it:

- It is a finding like any other: one while it lasts, an incident, the alert channels, a regression test from each failed trace.
- While `fast` is open, `slow` is not opened. They are the same failures.
- What a person resolved is not counted again. Otherwise the same bad hour would open the finding once more ten seconds later.
- The budget is of the agent that was asked, as its traces are (ADR-0050). An agent that is called by others has its own monitors
  only for the traces that begin with it.
- When the checks change, the count begins anew, as for the comparisons. When only the allowed rate changes, it does not.
- With 40% allowed, 14.4 times that is more than everything. The limit is then half way between the allowed rate and all.

## Cost

The rules are asked in the job that compares failure rates, at most once every 10 seconds per version. With nothing wrong only the last six
hours are read. With 1,000,000 results in 30 days: 6 ms, and 141 ms when the last six hours are bad and the month has to be read.

## Alternatives

- **An alert on a fixed rate** ("more than 5% in the last hour"). One line to explain, and either late or noisy, which is why the workbook
  goes on from there.
- **A sequential test.** The right tool for being asked after every trace. Its limits are hard to explain to the person who is woken up;
  five failures are not.
- **Export to a system that has SLOs.** Possible with the metrics that exist. The finding, its failed traces and the tests made from
  them would then be in two places.
