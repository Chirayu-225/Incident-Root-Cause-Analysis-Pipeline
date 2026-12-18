"""The fixed set of traces that both backends expose.

A trace is in the universe if it has an error span, or if its ID passes a fixed hash check (10% of traces).
The snapshot stores only these traces. The live backend applies the same rule, so both return the same results.
"""
from __future__ import annotations

KEEP_MOD = 10          # keep 1 in 10 traces by ID
TRACE_LIMIT = 50_000   # a Tempo search that returns this many results is treated as cut off


def in_universe(trace_id: str, error_ids: set[str]) -> bool:
    return trace_id in error_ids or int(trace_id[-8:], 16) % KEEP_MOD == 0
