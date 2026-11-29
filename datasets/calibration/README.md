# Calibration sets

`cs-task-completion.jsonl` is a **synthetic demo set**: 24 short customer-service cases with
`pass`/`fail` labels for the `task_completion` criterion, written by hand to illustrate the
calibration workflow (agent claims vs. observed state, false completion claims, correct
refusals). They are not labels from domain experts and say nothing about any real judge's
quality. Replace them with labels from your reviewers (the review queue can promote resolved
annotation tasks into a calibration set).

Item format (JSONL): `id`, `turns` (`[{role: user|assistant, content}]`) or `conversation`
(`USER: …` / `AGENT: …` lines), optional `tool_calls`, `state_changes`, `reference`,
`human_verdict` (`pass`|`fail`), optional `human_score`, `labeled_by`.
