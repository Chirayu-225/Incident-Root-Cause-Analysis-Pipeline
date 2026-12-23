# 0005: Stop tuning and freeze at v1-frozen

**Status:** accepted (2026-12-20)

**Context.** The agent prompt was tuned in Rounds 0 to 3 on 17 tune scenarios (`docs/prompt-changes.md`). A second run
of the Round 3 prompt on 8 of them gave a different cause in 4, with 5 correct against 3 correct. One run per scenario
cannot show a change of one scenario.

**Decision.** No more prompt rounds. The final agent prompt is the Round 3 prompt. The tag `v1-frozen` marks the state
from which the holdout is scored. After the first holdout result, nothing about the agent, the prompts, the validity
rule or the scoring changes (`docs/evaluation-protocol.md`, "Freeze").

**Consequences.** A later change is a new version of the agent. It is evaluated on scenarios that were not used before
(the v5 scenarios), and the earlier holdout result is kept. The known failures are recorded in `docs/prompt-changes.md`,
under "Final prompt".
