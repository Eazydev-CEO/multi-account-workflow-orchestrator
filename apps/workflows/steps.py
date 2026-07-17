"""Workflow step schema and validation.

A workflow definition is JSON:

    {
      "variables": {"message": "Hello {{account.name}}"},
      "steps": [
        {"id": "s1", "name": "Send update", "type": "provider_action",
         "config": {"action": "send_message", "params": {"text": "{{var.message}}"}}},
        {"id": "s2", "name": "Flag done", "type": "transform",
         "config": {"set": {"greeted": true}}},
        {"id": "s3", "name": "Branch", "type": "condition",
         "config": {"left": "{{ctx.greeted}}", "op": "eq", "right": true,
                    "then_goto": "s5", "else_goto": null}},
        {"id": "s4", "name": "Cool-off", "type": "delay", "config": {"seconds": 60}},
        {"id": "s5", "name": "Sign-off", "type": "approval",
         "config": {"message": "Approve the send?"}},
        {"id": "s6", "name": "Tell the team", "type": "notification",
         "config": {"title": "Run update", "body": "Step done", "level": "info"}},
        {"id": "s7", "name": "Finish", "type": "mark",
         "config": {"result": "success"}}
      ]
    }

Template placeholders: {{var.NAME}} (workflow variables, overridable per run),
{{ctx.NAME}} (values set by transform steps / step outputs), and
{{account.name}} / {{account.external_id}}. Rendering is plain string
substitution — never code evaluation.
"""
from __future__ import annotations

from typing import Any

MAX_STEPS = 50

STEP_TYPES = (
    "provider_action",   # API request through the approved provider adapter
    "transform",         # data transformation into the run context
    "condition",         # conditional branch
    "delay",             # wait
    "approval",          # approval checkpoint
    "notification",      # in-app/email notification
    "mark",              # explicit success/failure
)

CONDITION_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "contains", "truthy", "falsy")


class WorkflowValidationError(ValueError):
    """Raised with a list of human-readable problems."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


def _check_goto(value: Any, ids: set[str], field: str, step_label: str, problems: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, str) or value not in ids:
        problems.append(f"{step_label}: {field} '{value}' does not reference a step id.")


def validate_definition(definition: dict) -> dict:
    """Validate and normalise a workflow definition. Returns the cleaned dict
    (ids auto-assigned) or raises WorkflowValidationError."""
    problems: list[str] = []
    if not isinstance(definition, dict):
        raise WorkflowValidationError(["Definition must be a JSON object."])

    variables = definition.get("variables") or {}
    if not isinstance(variables, dict):
        problems.append("'variables' must be an object of name → default value.")
        variables = {}
    for key in variables:
        if not isinstance(key, str) or not key.isidentifier():
            problems.append(f"Variable name '{key}' must be a valid identifier.")

    raw_steps = definition.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise WorkflowValidationError(problems + ["Definition must contain a non-empty 'steps' list."])
    if len(raw_steps) > MAX_STEPS:
        problems.append(f"A workflow may have at most {MAX_STEPS} steps.")

    steps: list[dict] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            problems.append(f"Step {index + 1} must be an object.")
            continue
        step = dict(raw)
        step_id = step.get("id") or f"s{index + 1}"
        if not isinstance(step_id, str) or not step_id:
            problems.append(f"Step {index + 1}: invalid id.")
            step_id = f"s{index + 1}"
        if step_id in seen_ids:
            problems.append(f"Step id '{step_id}' is duplicated.")
        seen_ids.add(step_id)
        step["id"] = step_id
        step["name"] = str(step.get("name") or f"Step {index + 1}")[:120]
        step["config"] = step.get("config") if isinstance(step.get("config"), dict) else {}
        step_type = step.get("type")
        if step_type not in STEP_TYPES:
            problems.append(f"Step '{step_id}': unknown type '{step_type}'.")
            steps.append(step)
            continue
        steps.append(step)

    ids = {s["id"] for s in steps}
    for step in steps:
        label = f"Step '{step['id']}'"
        config = step["config"]
        step_type = step.get("type")
        if step_type == "provider_action":
            if not isinstance(config.get("action"), str) or not config.get("action"):
                problems.append(f"{label}: provider_action requires a string 'action'.")
            if "params" in config and not isinstance(config["params"], dict):
                problems.append(f"{label}: 'params' must be an object.")
        elif step_type == "transform":
            set_map = config.get("set")
            if not isinstance(set_map, dict) or not set_map:
                problems.append(f"{label}: transform requires a non-empty 'set' object.")
        elif step_type == "condition":
            if config.get("op") not in CONDITION_OPS:
                problems.append(f"{label}: condition op must be one of {', '.join(CONDITION_OPS)}.")
            if "left" not in config:
                problems.append(f"{label}: condition requires 'left'.")
            _check_goto(config.get("then_goto"), ids, "then_goto", label, problems)
            _check_goto(config.get("else_goto"), ids, "else_goto", label, problems)
        elif step_type == "delay":
            seconds = config.get("seconds")
            if not isinstance(seconds, (int, float)) or not (1 <= float(seconds) <= 86400):
                problems.append(f"{label}: delay 'seconds' must be between 1 and 86400.")
        elif step_type == "approval":
            if not isinstance(config.get("message", ""), str):
                problems.append(f"{label}: approval 'message' must be a string.")
        elif step_type == "notification":
            if not isinstance(config.get("title"), str) or not config.get("title"):
                problems.append(f"{label}: notification requires a 'title'.")
            if config.get("level", "info") not in ("info", "success", "warning", "error"):
                problems.append(f"{label}: notification level must be info/success/warning/error.")
        elif step_type == "mark":
            if config.get("result") not in ("success", "failure"):
                problems.append(f"{label}: mark 'result' must be 'success' or 'failure'.")

    if problems:
        raise WorkflowValidationError(problems)
    return {"variables": variables, "steps": steps}


def render_template_string(text: str, *, variables: dict, context: dict, account) -> str:
    """Safe {{placeholder}} substitution (no expression evaluation)."""
    if not isinstance(text, str) or "{{" not in text:
        return text
    replacements: dict[str, Any] = {}
    for key, value in (variables or {}).items():
        replacements[f"var.{key}"] = value
    for key, value in (context or {}).items():
        replacements[f"ctx.{key}"] = value
    if account is not None:
        replacements["account.name"] = getattr(account, "name", "")
        replacements["account.external_id"] = getattr(account, "external_id", "")
        replacements["account.provider"] = getattr(account, "provider", "")
    result = text
    for key, value in replacements.items():
        result = result.replace("{{" + key + "}}", str(value))
        result = result.replace("{{ " + key + " }}", str(value))
    return result


def render_params(params: Any, *, variables: dict, context: dict, account) -> Any:
    """Recursively render placeholders inside step params."""
    if isinstance(params, dict):
        return {
            key: render_params(value, variables=variables, context=context, account=account)
            for key, value in params.items()
        }
    if isinstance(params, list):
        return [render_params(item, variables=variables, context=context, account=account) for item in params]
    if isinstance(params, str):
        return render_template_string(params, variables=variables, context=context, account=account)
    return params
