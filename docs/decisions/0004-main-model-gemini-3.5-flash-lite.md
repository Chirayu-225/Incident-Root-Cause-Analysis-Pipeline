# 0004: Main model for tuning and holdout is gemini-3.5-flash-lite

**Status:** accepted (2026-12-20)

**Context.** The Groq free tier is now 10 requests/min and 100/day. Gemma 4 31B (`gemma-4-31b-it`) failed 20 of 22
requests with 503 errors and timeouts on 2026-12-20. `gemini-3.5-flash-lite` had 0 provider errors in the trial
(22 requests, 3 scenarios).

**Decision.** `gemini-3.5-flash-lite` is the main model for tuning and for the holdout. One model for both; no
switching between them. It is `llm.primary` in `config/settings.yaml`. There is no fallback.

**Consequences.** A scenario that fails on a provider error is `provider_failed` and is not scored. The model
cannot change after an agent score on the holdout exists. This does not say the model is good: the trial had 3
scenarios. Free-tier limits (15 requests/min, 500/day) are in `config/settings.yaml` and enforced by the client.
