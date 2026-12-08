"""agy (Antigravity CLI): its hook payloads read as the hook's own events, and the hook's output written back.

agy sends one JSON object per event on stdin (camelCase keys: conversationId, rootConversationId, cwd, transcriptPath,
lastUserInput, hookEventName, and toolCall {name, args} for a tool) and reads one JSON object on stdout. It has no
prompt event and no context for a tool call: the hook takes the prompt from the PreInvocation that starts a turn
(invocationNum 0), and gives the context of a session start, a prompt or a tool call as injectSteps at the next
PreInvocation, before the model is called again. A PreToolUse refusal is {"decision": "deny", "reason": ...}; a tool
call the hook does not refuse gets no output, so agy's own approval applies. A subagent's conversation (conversationId
other than rootConversationId) is a subagent context of the root's session.
"""
import json

# agy's built-in tools as the tools of the hook's own events; any other tool keeps its name
TOOLS = {"run_command": "Bash", "read_file": "Read", "view_file": "Read", "view_file_outline": "Read",
         "view_code_item": "Read", "write_file": "Write", "write_to_file": "Write", "create_file": "Write",
         "edit_file": "Edit", "replace_file_content": "Edit", "multi_replace_file_content": "Edit",
         "str_replace_editor": "Edit", "read_url_content": "WebFetch", "search_web": "WebSearch",
         "ask_question": "AskUserQuestion"}
# the PreToolUse matcher of `memo-cross setup agy`; a question is seen only after it, for its answers
MATCHER = "|".join(t for t in TOOLS if t != "ask_question")
# argument names of agy's tools as the hook's own
ARGS = {"CommandLine": "command", "Path": "file_path", "TargetFile": "file_path", "AbsolutePath": "file_path",
        "FilePath": "file_path", "Cwd": "workdir", "Url": "url", "Query": "query", "Content": "content"}


def tool_call(d):
    """(tool name, tool input) of a payload's toolCall, in the names the hook reads."""
    call = d.get("toolCall") if isinstance(d.get("toolCall"), dict) else {}
    name, args = str(call.get("name") or ""), call.get("args") if isinstance(call.get("args"), dict) else {}
    t = {ARGS.get(k, k): v for k, v in args.items()}
    return TOOLS.get(name, name), t


def base(d):
    """The fields of the hook's own events that every agy payload gives: the session is the root conversation, and a
    subagent's conversation is its agent_id."""
    conv = str(d.get("conversationId") or "")
    root = str(d.get("rootConversationId") or conv)
    h = {"session_id": root, "cwd": str(d.get("cwd") or ""), "transcript_path": str(d.get("transcriptPath") or "")}
    if conv and conv != root:
        h["agent_id"] = conv
    return h


def context(out):
    """The context text of an output of the hook: additionalContext in a JSON object, or the text itself."""
    if not out:
        return ""
    try:
        d = json.loads(out)
    except ValueError:
        return out
    hs = d.get("hookSpecificOutput") if isinstance(d, dict) else None
    return str(hs.get("additionalContext") or "") if isinstance(hs, dict) else ""


def denial(out):
    """The reason of a PreToolUse refusal in an output of the hook ('' when it is not one)."""
    try:
        hs = json.loads(out).get("hookSpecificOutput") if out else None
    except (ValueError, AttributeError):
        return ""
    if isinstance(hs, dict) and hs.get("permissionDecision") == "deny":
        return str(hs.get("permissionDecisionReason") or "")
    return ""


def inject(texts):
    texts = [x for x in texts if x]
    if not texts:
        return ""
    return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(texts)}}]}, ensure_ascii=False)


def run(hk, d):
    """One agy event: the stdout text for agy ('' for none)."""
    from . import selector
    ev = str(d.get("hookEventName") or "")
    h = base(d)
    if ev == "Stop":
        reason = hk.stop(dict(h, hook_event_name="Stop", stop_hook_active=bool(d.get("continuationActive"))))
        return json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False) if reason else ""
    if ev not in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse"):
        return ""
    sub_ctx = bool(h.get("agent_id"))
    if sub_ctx and ev == "SessionStart":                   # a subagent's start is not the session's
        return ""
    hk.in_run = True
    st, path = hk.load(h)
    sub = st.setdefault("agents", {}).setdefault(h["agent_id"], {}) if sub_ctx else st
    out, logged = "", ev
    try:
        if ev == "PreToolUse":
            name, t = tool_call(d)
            if hk.layers:
                hk.want_refresh = selector.index(hk).stale()
            got = hk.on_tool(dict(h, hook_event_name="PreToolUse", tool_name=name, tool_input=t), st)
            reason = denial(got)
            if reason:
                out = json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False)
            elif context(got):
                sub.setdefault("agy_queue", []).append(context(got))
                hk.dirty = True
        elif ev == "PostToolUse":
            name, t = tool_call(d)
            if hk.layers:
                selector.on_post(hk, dict(h, hook_event_name="PostToolUse", tool_name=name, tool_input=t,
                                          tool_response=d.get("result")), st)
        else:
            texts = []
            if ev == "SessionStart":                        # the same conversation again is a resume
                source = "resume" if "work" in st else "startup"
                if hk.layers:
                    hk.want_refresh = selector.index(hk).stale()
                texts.append(context(hk.event("SessionStart", dict(h, hook_event_name="SessionStart", source=source), st)))
            elif not sub_ctx and d.get("invocationNum") == 0 and d.get("lastUserInput"):
                logged = "UserPromptSubmit"                 # the first model call of a turn: the user's prompt
                if hk.layers:
                    hk.want_refresh = selector.index(hk).stale()
                texts.append(context(hk.event("UserPromptSubmit", dict(h, hook_event_name="UserPromptSubmit",
                                                                       prompt=str(d["lastUserInput"])), st)))
            queued = sub.pop("agy_queue", None)
            if queued:
                hk.dirty = True
            out = inject((queued or []) + texts)
    finally:
        hk.save(st, path)
    hk.log(logged, h["session_id"])
    return out
