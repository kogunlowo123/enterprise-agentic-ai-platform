from __future__ import annotations

import pytest

from agent_runtime import BudgetExceeded, BudgetMeter
from enterprise_ai_contracts.records import BudgetUsage, WorkflowBudget


def meter(usage: BudgetUsage | None = None, active: float = 0.0, **limits: float) -> BudgetMeter:
    return BudgetMeter(WorkflowBudget(**limits), usage or BudgetUsage(), active_seconds=active)  # type: ignore[arg-type]


def test_usage_accumulates_across_steps() -> None:
    m = meter(BudgetUsage(steps=2, model_calls=3, tool_calls=1, estimated_cost_usd=0.01))
    assert m.start_step() == 3
    m.before_model_call()
    m.after_model_call(100, 50, 0.002)
    m.before_tool_call()
    usage = m.usage()
    assert (usage.steps, usage.model_calls, usage.tool_calls) == (3, 4, 2)
    assert (usage.input_tokens, usage.output_tokens) == (100, 50)
    assert usage.estimated_cost_usd == pytest.approx(0.012)


@pytest.mark.parametrize(
    ("limit", "spend"),
    [
        ("max_steps", lambda m: (m.start_step(), m.start_step())),
        ("max_model_calls", lambda m: (m.before_model_call(), m.before_model_call())),
        ("max_tool_calls", lambda m: (m.before_tool_call(), m.before_tool_call())),
    ],
)
def test_count_limits_stop_the_call_that_would_exceed_them(limit: str, spend: object) -> None:
    m = meter(**{limit: 1})
    with pytest.raises(BudgetExceeded) as raised:
        spend(m)  # type: ignore[operator]
    assert raised.value.limit == limit


def test_cost_limit_blocks_further_calls_once_exceeded() -> None:
    m = meter(max_estimated_cost_usd=0.001)
    m.before_model_call()
    m.after_model_call(1000, 1000, 0.005)
    for spend in (m.before_model_call, m.before_tool_call, m.start_step):
        with pytest.raises(BudgetExceeded) as raised:
            spend()
        assert raised.value.limit == "max_estimated_cost_usd"


def test_duration_limit_counts_time_from_earlier_steps() -> None:
    m = meter(active=5.0, max_duration_seconds=4)
    with pytest.raises(BudgetExceeded) as raised:
        m.start_step()
    assert raised.value.limit == "max_duration_seconds"
