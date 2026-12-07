# IncidentPilot evaluation

10 seeded incidents in `demo-orders-service`, each with a known culprit commit. Six have a harmless later commit to the same file, so picking the newest commit is not enough.

## Baseline (no LLM)

_Run 2026-12-07 20:25 UTC, 10 incidents._

| Metric | Value |
|---|---|
| Culprit commit ranked #1 | 40% |
| Culprit commit in top 3 | 100% |
| Root-cause file correct | 100% |
| Average time per incident | 0.5 s |
| Average tokens per incident | 0 |

| Incident | #1 | Top 3 | File | Time | Error |
|---|---|---|---|---|---|
| missing-discount-code | no | yes | yes | 0.3 s |  |
| non-terminating-division | yes | yes | yes | 0.4 s |  |
| empty-warehouse-list | no | yes | yes | 0.5 s |  |
| inverted-capture-guard | yes | yes | yes | 0.5 s |  |
| wrong-date-format | no | yes | yes | 0.5 s |  |
| tier-parsed-as-int | yes | yes | yes | 0.5 s |  |
| integer-cast-to-long | no | yes | yes | 0.5 s |  |
| missing-email-check | no | yes | yes | 0.6 s |  |
| enum-spelling | yes | yes | yes | 0.5 s |  |
| remove-while-iterating | no | yes | yes | 0.6 s |  |
