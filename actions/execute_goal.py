"""
execute_goal.py — JARVIS's primary multi-step action tool.

The Live voice model stays a sharp front-end: single instant keys go straight to
computer_control, but ANY multi-step, app-control or browser task is handed here
in one call. This delegates to agents/smart_executor.SmartExecutor, which plans
and verifies each step instead of the voice model firing blind clicks.
"""
from __future__ import annotations


def execute_goal(parameters, speak=None, **kwargs):
    params = parameters or {}
    goal = str(params.get("goal", "") or "").strip()
    context = str(params.get("context", "") or "").strip()
    if not goal:
        return "No goal was given to execute_goal."
    try:
        from agents.smart_executor import SmartExecutor
    except Exception as e:
        return "execute_goal could not load the executor: %s" % e
    try:
        return SmartExecutor().run(goal, context)
    except Exception as e:
        return "execute_goal failed: %s" % e


TOOL = {
    "name": "execute_goal",
    "description": (
        "Delegate a MULTI-STEP goal to the agentic executor: app control, "
        "browser tasks, UI automation, anything that needs several actions in "
        "order. Give the whole goal in one call (e.g. 'Play Fav Songs in Chrome "
        "tab 2', 'Purge RAM and autosave in After Effects'); the executor "
        "observes the window, UIA tree and screen, acts with keys/scripts/exact "
        "clicks, verifies each step, and returns a concise result. Use this "
        "instead of firing individual clicks for any task that is not a single "
        "instant key."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "goal": {
                "type": "STRING",
                "description": "The full high-level goal to accomplish, in one line.",
            },
            "context": {
                "type": "STRING",
                "description": "Optional extra detail: target app, tab, file, or constraint.",
            },
        },
        "required": ["goal"],
    },
    "handler": execute_goal,
    "tier": "core",
    "brief": "Run a multi-step goal (app control, browser, UI automation) end to end.",
}
