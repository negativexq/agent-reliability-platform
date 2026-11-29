# Experiments and the evaluation review queue

## Experiments

**Evaluation → Experiments → New experiment**: pick an agent, a baseline and a candidate
version, a suite and optional repeats. Both runs start immediately and pin the same scenario
versions. **Compare existing runs** attaches two finished runs instead.

The detail page shows:

- a **comparability banner** listing every reason the runs are not comparable (run not
  completed, different dataset, different scenario digests, evaluator versions or repeats);
- the **trade-off** (quality, reliability, latency, cost) with improved / regressed / within
  noise / unknown, and an explicit note that no winner is declared;
- **Overall** metrics with both values, intervals, delta and verdict. Rates are "within noise"
  when the 95% Wilson intervals overlap; latency changes under 10% or 5 ms are noise;
  agent cost is unknown unless reported;
- **Categories**, **Controls** (failures per control), **Config diff** between versions;
- **Scenarios** classified as newly failing, regression, newly passing, improvement,
  unchanged, inconclusive or incomparable, with a **side-by-side** view per repeat:
  conversation, tool sequence, state changes and failing assertions, plus trace links.

API: `POST /experiments`, `POST /experiments/attach`, `GET /experiments/{id}`,
`GET /experiments/{id}/cases/{case_key}`, `GET /compare/runs?baseline=&candidate=`.

## Review queue (evaluation labels, not release approvals)

Release approvals live on the release page and are bound to a decision's evidence. The
review queue is separate: humans label agent behaviour to measure and calibrate judges.

- Create tasks from a run (**Send to review**: every judge result, failed, inconclusive or all
  executions) or from one execution (**Human review** in the execution panel). Tasks are
  de-duplicated per execution, criterion and judge result.
- `required_annotations` 1–5; optional assignees.
- **Blind review:** until you submit, other labels and the judge's verdict are hidden.
- Labels are immutable (database trigger). When all required labels agree, the task resolves
  by consensus; otherwise it moves to **disagreement**.
- **Adjudication** needs the reviewer role, a comment, and someone who did not label the task.
- A resolved task can be **promoted** into a calibration set with the same criterion.
- The queue header shows inter-rater agreement (pooled pairwise agreement, κ) and live
  judge-vs-reviewer agreement. Calibration runs remain the controlled measurement.
