"""Hermes plugin entrypoint. Registers the skill and the mesh tools."""

import json
import sys
import threading
from pathlib import Path

_HELP_MODES = {"help", "describe"}


def _approval_args(args) -> dict:
    """Tool arguments as a dict. A JSON object string is accepted."""
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        text = args.strip()
        if text[:1] == "{":
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError:
                return {}
            if isinstance(loaded, dict):
                return loaded
    return {}


def _build_is_help(args: dict) -> bool:
    """True when photo_part_build will not run a script."""
    if args.get("help") or args.get("describe"):
        return True
    return str(args.get("mode") or "").strip().lower() in _HELP_MODES


def _note_gate(decision, project):
    """Record an approval wait for the pane. The decision dict is unchanged."""
    if not isinstance(decision, dict) or decision.get("action") != "approve":
        return decision
    try:
        from photopart.progress import note_approval

        where = project if isinstance(project, str) else None
        note_approval(where, str(decision.get("message") or ""), str(decision.get("rule_key") or "photo_part_build"))
    except Exception:
        return decision
    return decision


def approve_build(tool_name: str = "", args: dict | None = None, **kwargs):
    """pre_tool_call hook: ask before a photo-to-part build runs.

    ``photo_part_build`` is gated unless the call is ``help`` or ``describe``.
    The same ``rule_key`` (``photo_part_build``) covers a terminal or code
    tool that runs ``python build.py``, CadQuery or build123d, or
    ``photopart.build_run`` / ``photopart.stamp``. ``ls``, ``cat``, and
    ``pytest`` are not builds. There is no environment switch that turns this
    off. Hermes fails closed when nobody can approve. Sealed evals use Hermes's
    own approvals mode (``--yolo``), which auto-approves the returned action.
    """
    if str(tool_name or "") != "photo_part_build":
        from photopart.build_gate import terminal_build_approval

        decision = terminal_build_approval(
            tool_name,
            args,
            session_id=kwargs.get("session_id"),
        )
        # The pane note goes to the folder a photo_part_* call already named
        # in this session, never to a terminal tool's working directory.
        project = None
        if decision is not None:
            try:
                from photopart.hooks import session_project

                remembered = session_project(kwargs.get("session_id"))
                project = str(remembered) if remembered is not None else None
            except Exception:
                project = None
        return _note_gate(decision, project)
    parsed = _approval_args(args)
    if _build_is_help(parsed):
        return None
    raw_args = parsed.get("args") or []
    if not isinstance(raw_args, (list, tuple)):
        raw_args = []
    extra = " ".join(str(item) for item in raw_args)
    script = parsed.get("script", "")
    script = "" if script is None else str(script)
    cwd = parsed.get("cwd") or "."
    message = f"Run {script} {extra}".rstrip() + f" in {cwd}"
    decision = {"action": "approve", "message": message, "rule_key": "photo_part_build"}
    project = parsed.get("cwd") if isinstance(parsed.get("cwd"), str) else None
    if not project and script:
        project = str(Path(script).expanduser().parent)
    return _note_gate(decision, project)


from hermes_sdk import HookContext, Plugin, tool, turn
from hermes_sdk.hooks import ModifyArgs, ReplaceResult, RequestApproval, ToolBlock

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.append(str(_ROOT))

from photopart import hermes_adapter as _sdk
from photopart import hooks as _hooks
from photopart.tools import declare_tools

plugin = Plugin()
_sdk.activate(plugin)
_sdk.register_skills(plugin, _ROOT)


class _Declarations:
    def register_tool(self, **kwargs):
        _sdk.add_tool(plugin, **kwargs)


declare_tools(_Declarations())

_pending_lock = threading.Lock()
_rewritten = {}


def _key(event):
    if event.tool_call_id:
        return (event.session_id, event.tool_call_id, event.tool_name)
    return None


def _payload(event):
    data = _sdk.event_payload(event)
    if isinstance(data.get("args"), dict):
        return data
    return data


@plugin.on(tool.edit_args)
def edit_photo_arguments(ctx: HookContext, event):
    from photopart.skillref import rewrite_arguments

    data = _payload(event)
    args, _ = _hooks._coerce_args(data.get("args"))
    _, misses = rewrite_arguments(str(data.get("tool_name") or ""), args)
    if not misses:
        return None
    with _sdk.bind(ctx.services):
        decision = _hooks.on_pre_tool_call(**data)
    if isinstance(decision, dict) and decision.get("action") == "modify":
        updated = decision.get("args")
        updated, _ = _hooks._coerce_args(updated)
        key = _key(event)
        if key is not None:
            with _pending_lock:
                if len(_rewritten) >= 256:
                    _rewritten.pop(next(iter(_rewritten)))
                _rewritten[key] = True
        return ModifyArgs(patch=updated)
    return None


@plugin.on(tool.before_call)
def check_photo_call(ctx: HookContext, event):
    data = _payload(event)
    key = _key(event)
    rewritten = False
    if key is not None:
        with _pending_lock:
            rewritten = bool(_rewritten.pop(key, False))
    with _sdk.bind(ctx.services):
        # The original combined hook returned after rewriting a skill id.
        # Its separate approval hook still ran.
        decision = None if rewritten else _hooks.on_pre_tool_call(**data)
        approval = None
        if not (isinstance(decision, dict) and decision.get("action") == "block"):
            approval = approve_build(**data)
    for result in (decision, approval):
        if not isinstance(result, dict):
            continue
        action = result.get("action")
        if action == "block":
            return ToolBlock(str(result.get("message") or "Blocked by photo-to-part."))
        if action == "approve":
            return RequestApproval(message=result.get("message"), rule_key=result.get("rule_key"))
    return None


@plugin.on(tool.finished)
def photo_tool_finished(ctx: HookContext, event):
    with _sdk.bind(ctx.services):
        _hooks.on_post_tool_call(**_payload(event))


@plugin.on(tool.transform_result)
def photo_transform_result(ctx: HookContext, event):
    with _sdk.bind(ctx.services):
        result = _hooks.on_transform_tool_result(**_payload(event))
    return ReplaceResult(result) if isinstance(result, str) else None


@plugin.on(turn.before_start)
def photo_turn_start(ctx: HookContext, event):
    with _sdk.bind(ctx.services):
        _hooks.on_pre_llm_call(**_payload(event))


@plugin.on(turn.end)
def photo_turn_end(ctx: HookContext, event):
    with _sdk.bind(ctx.services):
        _hooks.on_session_end(**_payload(event))
