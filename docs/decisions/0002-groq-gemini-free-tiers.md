# 0002: Groq with Gemini fallback, no local model

**Status:** accepted; the choice of main model is replaced by 0004

**Context.** The project has no budget. No local model is installed.

**Decision.** Groq is the primary provider and Gemini the fallback, both through the OpenAI-compatible chat API.
JSON mode plus Pydantic validation replaces native tool calling, so both providers behave the same. Every reply
is cached on disk.

**Consequences.** Free-tier rate limits slow large runs; spread them over days. Models can change or disappear;
pin the model name in `config/settings.yaml` and record it next to every score. Free tiers may use prompts for
training; the data here is synthetic, so this is acceptable.
