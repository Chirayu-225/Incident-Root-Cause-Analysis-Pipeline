"""The agent: a tool loop with a step limit."""
from __future__ import annotations

from rca.agent.prompts import agent_system_prompt, alert_message
from rca.agent.schema import Action
from rca.agent.tools import ToolRegistry
from rca.backends.base import TelemetryBackend
from rca.config import settings
from rca.llm.client import BudgetStop, LLMError, ScenarioTimeout, Usage


def run_agent(backend: TelemetryBackend, llm, max_steps: int | None = None, defense: bool = True,
              token_budget: int | None = None) -> dict:
    max_steps = max_steps or settings()["max_steps"]
    token_budget = token_budget or settings().get("token_budget")
    reg = ToolRegistry(backend, defense=defense)
    usage = Usage()
    messages = [
        {"role": "system", "content": agent_system_prompt(max_steps, defense)},
        {"role": "user", "content": alert_message(backend.alert())},
    ]
    report, error, steps, rejected, status = None, None, 0, False, None

    for _ in range(max_steps + 2):  # tool calls, the final report, one rejected report
        limit_hit = steps >= max_steps
        if limit_hit:
            messages.append({"role": "user", "content": "Step limit reached. Reply now with the final report."})
        try:
            action, meta = llm.complete(messages, Action)
        except ScenarioTimeout as e:
            error, status = f"timeout: {e}", "timeout"
            break
        except BudgetStop as e:
            error, status = str(e), "budget_stop"
            break
        except LLMError as e:
            error = str(e)
            break
        usage.add(meta)
        if token_budget and usage.total_tokens > token_budget:
            error, status = f"token budget exceeded ({usage.total_tokens} > {token_budget})", "budget"
            break
        messages.append({"role": "assistant", "content": action.model_dump_json(exclude_none=True)})
        if action.action == "final":
            cited = {c for p in action.report.evidence for c in (p.call_id, p.ref_call_id) if c}
            unknown = sorted(cited - set(reg.by_id()))
            if unknown and not limit_hit and not rejected:
                rejected = True
                messages.append({"role": "user", "content": f"Report rejected: you never got {', '.join(unknown)}. "
                                                            "Call tools and cite only results you received."})
                continue
            report = action.report
            break
        if limit_hit:
            error = "no final report after the step limit"
            break
        call_id, result = reg.call(action.tool, action.args)
        steps += 1
        messages.append({"role": "user", "content": reg.render(call_id, result)})

    return {"report": report.model_dump() if report else None, "calls": reg.calls,
            "steps": steps, "error": error, "usage": usage.as_dict(),
            "status": status or ("ok" if report else "error")}
