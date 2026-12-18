# 0003: Record once, evaluate from snapshots

**Status:** accepted

**Context.** The full stack and LLM calls together need too much RAM and time for repeated runs.

**Decision.** Recording needs the live stack and no LLM. Evaluation needs the LLM and snapshot files and no live
stack. Each scenario starts from a clean stack. Data after the alert time is never stored.

**Consequences.** Evals are repeatable and cheap. Snapshots must be checked for leaks before use. The full set is
too large for the repo; keep 3 samples in the repo and publish the rest as a release or dataset.
