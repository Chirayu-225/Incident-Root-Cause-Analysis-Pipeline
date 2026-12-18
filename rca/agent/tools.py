"""Tool registry: runs read-only tools and records every call with an ID."""
from __future__ import annotations

import json

from rca.backends.base import TelemetryBackend, ToolError

TOOL_SPECS = {
    "query_metrics": "args: service, metric, start, end. Returns points [[ts, value]] and a summary "
                     "(min, max, mean, first, last).",
    "search_logs": "args: service (or 'any'), severity (minimum level: DEBUG|INFO|WARN|ERROR), substring "
                   "(may be empty), start, end. Returns count and the latest lines with trace_id.",
    "find_traces": "args: service, min_duration_ms, status (ok|error|any), start, end. "
                   "Returns the slowest matching traces.",
    "get_trace": "args: trace_id. Returns all spans of one trace.",
    "list_deploy_events": "args: start, end. Returns deploys and config changes.",
    "get_service_map": "no args. Returns which service calls which.",
}
MAX_RESULT_CHARS = 12000


class ToolRegistry:
    def __init__(self, backend: TelemetryBackend, defense: bool = True):
        self.backend = backend
        self.defense = defense
        self.calls: list[dict] = []

    def call(self, tool: str, args: dict) -> tuple[str, dict]:
        call_id = f"call_{len(self.calls) + 1}"
        if tool not in TOOL_SPECS:
            result = {"error": f"unknown tool {tool!r}; use one of {list(TOOL_SPECS)}"}
        else:
            try:
                result = getattr(self.backend, tool)(**(args or {}))
            except ToolError as e:
                result = {"error": str(e)}
            except TypeError as e:
                result = {"error": f"bad arguments: {e}"}
        self.calls.append({"call_id": call_id, "tool": tool, "args": args, "result": result})
        return call_id, result

    def by_id(self) -> dict[str, dict]:
        return {c["call_id"]: c for c in self.calls}

    def render(self, call_id: str, result: dict) -> str:
        data = json.dumps(result, separators=(",", ":"))
        if len(data) > MAX_RESULT_CHARS:
            data = data[:MAX_RESULT_CHARS] + '..."(truncated)"'
        if not self.defense:
            return f"Result of {call_id}:\n{data}"
        # Defense: wrap as data, and escape '<' so log text cannot close the wrapper.
        data = data.replace("<", "\\u003c")
        return f'<tool_data call_id="{call_id}">\n{data}\n</tool_data>'
