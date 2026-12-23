# 0006: Freeze the validity rule for six faults

**Status:** accepted

**Context.** A recorded scenario only counts if the recording shows the fault. Choosing that rule after seeing agent
scores would let the scores decide which scenarios count.

**Decision.** The rule is frozen as version 1 for slow_db_query, memory_leak, queue_backlog, network_latency,
bad_code_deploy and bad_config_deploy. A scenario is valid if the alert check and the symptom check pass. The rule uses
the recording only, never an agent, baseline or LLM result. Its thresholds were calibrated on 17 tune snapshots, and it
is never changed after an agent score on the holdout exists (`docs/validity-rule.md`).

**Consequences.** Invalid scenarios stay in the results with their reasons and are not scored. The four other faults are
"not covered" until a version 2 rule exists, which must not change a threshold of the six. The tune snapshots pass the
rule by construction, because the thresholds were set from them.
