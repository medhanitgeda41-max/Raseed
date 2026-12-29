"""Raseed agent package.

Imports are intentionally lazy so the FastAPI service can load the agent without
loading any presentation-layer framework.
"""
from __future__ import annotations

__all__ = [
    "AgentState", "build_or_update_recovery_plan", "evaluate_action_result",
    "create_agent_graph", "get_journey_step", "execute_chat_turn",
    "show_panel", "check_automatic_alerts",
]


def __getattr__(name: str):
    if name == "AgentState":
        from agent.state import AgentState
        return AgentState
    if name == "build_or_update_recovery_plan":
        from agent.recovery_planner import build_or_update_recovery_plan
        return build_or_update_recovery_plan
    if name == "evaluate_action_result":
        from agent.evaluator import evaluate_action_result
        return evaluate_action_result
    if name == "create_agent_graph":
        from agent.graph import create_agent_graph
        return create_agent_graph
    if name in {"get_journey_step", "execute_chat_turn", "show_panel", "check_automatic_alerts"}:
        from agent import chat_agent
        return getattr(chat_agent, name)
    raise AttributeError(name)
