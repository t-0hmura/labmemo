"""agy (Antigravity CLI): its hook payloads read as the hook's own events, and the hook's output written back.

agy sends one JSON object per event on stdin (camelCase keys: conversationId, rootConversationId, cwd, transcriptPath,
lastUserInput, hookEventName, and toolCall {name, args} for a tool) and reads one JSON object on stdout. It has no
prompt event and no context for a tool call: the hook takes the prompt from the PreInvocation that starts a turn
(invocationNum 0) and gives its context there as injectSteps, while the context of a tool call arrives as injectSteps
at the next PreInvocation, before the model is called again. A PreToolUse refusal is {"decision": "deny", "reason": ...};
a tool call the hook does not refuse gets no output, so agy's own approval applies. A subagent's conversation
(conversationId other than rootConversationId) is a subagent context of the root's session.

Two things agy does not say in an event are read from its transcript (JSON lines with type and created_at): a CHECKPOINT
line is a compaction, after which the state and the user's statements are given again; and a turn that a background
task's notification starts carries the previous prompt again as lastUserInput, which is a new prompt only when a
USER_INPUT line came after the one that belongs to the prompt already seen.
"""
import hashlib
import json
import os

# agy's built-in tools as the tools of the hook's own events; any other tool keeps its name
TOOLS = {"run_command": "Bash", "read_file": "Read", "view_file": "Read", "view_file_outline": "Read",
         "view_code_item": "Read", "write_file": "Write", "write_to_file": "Write", "create_file": "Write",
         "edit_file": "Edit", "replace_file_content": "Edit", "multi_replace_file_content": "MultiEdit",
         "str_replace_editor": "Edit", "grep_search": "Grep", "find_by_name": "Glob", "list_dir": "Glob",
         "invoke_subagent": "Agent", "read_url_content": "WebFetch", "search_web": "WebSearch",
         "ask_question": "AskUserQuestion"}
# the PreToolUse matcher of `labmemo setup agy`; a question is seen only after it, for its answers
MATCHER = "|".join(t for t in TOOLS if t != "ask_question")
# argument names of agy's tools as the hook's own
ARGS = {"CommandLine": "command", "Path": "file_path", "TargetFile": "file_path", "AbsolutePath": "file_path",
        "FilePath": "file_path", "DirectoryPath": "path", "SearchPath": "path", "Cwd": "workdir", "Url": "url",
        "Query": "query", "Content": "content", "CodeContent": "content", "Target": "old_string",
        "Replacement": "new_string", "TargetContent": "old_string", "ReplacementContent": "new_string"}
AGENT_ARGS = {"Prompt": "prompt", "TypeName": "subagent_type", "Role": "description"}


def _edit_chunk(c):
    if not isinstance(c, dict):
        return c
    return {ARGS.get(k, k): v for k, v in c.items()}


def tool_call(d):
    """(tool name, tool input) of a payload's toolCall, in the names the hook reads."""
    call = d.get("toolCall") if isinstance(d.get("toolCall"), dict) else {}
    name, args = str(call.get("name") or ""), call.get("args") if isinstance(call.get("args"), dict) else {}
    mapped = TOOLS.get(name, name)
    extra = AGENT_ARGS if mapped == "Agent" else {}
    t = {extra.get(k, ARGS.get(k, k)): v for k, v in args.items()}
    for k in ("Edits", "ReplacementChunks"):
        if isinstance(t.get(k), list):
            t["edits"] = [_edit_chunk(c) for c in t.pop(k)]
            if mapped == "Edit":
                mapped = "MultiEdit"
    return mapped, t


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


REREAD = 256 << 10            # bytes read again at each call before the place in the transcript is saved


def progress(st, path):
    """(whether a compaction came since the last call, the newest user input's step and time) from the transcript, read from
    where the last call left off. The first call of a session only takes its place, whatever came before."""
    seen = st.get("agy_tx")
    first = not isinstance(seen, dict) or seen.get("path") != path
    if first:
        seen = {"path": path, "off": 0, "input": ""}
    compacted, newest, off = False, seen["input"], seen["off"]
    try:
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size < off:          # written anew
                off, first = 0, True
            f.seek(off)
            data = f.read()
    except (OSError, ValueError):
        return False, newest
    data = data[:data.rfind(b"\n") + 1]
    for line in data.splitlines():
        if b"CHECKPOINT" not in line and b"USER_INPUT" not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        if r.get("type") == "CHECKPOINT":
            compacted = True
        elif r.get("type") == "USER_INPUT":
            newest = "%s %s" % (r.get("step_index"), r.get("created_at"))
    if first or compacted or len(data) > REREAD:
        st["agy_tx"] = {"path": path, "off": off + len(data), "input": newest}
    return compacted and not first, newest


def repeated(st, prompt, newest):
    """Whether a turn's prompt is the last one again, with no user input since; a new one is remembered with its input
    line. The line may reach the transcript only after the hook ran: the first line that comes then belongs to it."""
    digest = hashlib.sha256(prompt.encode("utf-8", "replace")).hexdigest()[:16]
    last = st.get("agy_prompt") or {"digest": "", "input": "", "late": False}
    if last["digest"] == digest and (newest == last["input"] or last["late"]):
        if newest != last["input"]:
            st["agy_prompt"] = {"digest": digest, "input": newest, "late": False}
        return True
    st["agy_prompt"] = {"digest": digest, "input": newest, "late": newest == last["input"]}
    return False


def merge_agy(outs, hooks, d):
    """Merge agy hook outputs across several spaces: any refusal wins, and extra tool contexts queue in the primary space."""
    outs = [o for o in outs if o]
    if len(hooks) > 1 and str(d.get("hookEventName") or "") == "PreToolUse":
        h0 = base(d)
        sub_id = h0.get("agent_id")
        moved = []
        for hk in hooks[1:]:
            st, p = hk.load(h0)
            q = None
            try:
                sub = st.get("agents", {}).get(sub_id, {}) if sub_id else st
                q = sub.pop("agy_queue", None) if isinstance(sub, dict) else None
                if q:
                    moved.extend(q)
                    hk.dirty = True
            finally:
                hk.save(st, p, write=bool(q))
        if moved:
            st0, p0 = hooks[0].load(h0)
            try:
                sub0 = st0.setdefault("agents", {}).setdefault(sub_id, {}) if sub_id else st0
                sub0.setdefault("agy_queue", []).extend(moved)
                hooks[0].dirty = True
            finally:
                hooks[0].save(st0, p0, write=True)
    if len(outs) < 2:
        return outs[0] if outs else ""
    parsed = []
    for o in outs:
        try:
            parsed.append(json.loads(o))
        except ValueError:
            pass
    denials = [r for r in parsed if isinstance(r, dict) and r.get("decision") == "deny"]
    if denials:
        reasons = [str(r.get("reason") or "") for r in denials if r.get("reason")]
        return json.dumps({"decision": "deny", "reason": "\n\n".join(reasons)}, ensure_ascii=False)
    steps = [s.get("systemMessage", {}).get("systemMessage")
             for r in parsed if isinstance(r, dict)
             for s in (r.get("injectSteps") or []) if isinstance(s, dict)]
    return inject([x for x in steps if x])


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
            selector.on_post(hk, dict(h, hook_event_name="PostToolUse", tool_name=name, tool_input=t,
                                      tool_response=d.get("result")), st)
        else:
            texts, before = [], st.get("agy_tx")
            compacted, newest = (False, "") if sub_ctx or ev == "SessionStart" else progress(st, h["transcript_path"])
            if st.get("agy_tx") != before:
                hk.dirty = True
            if compacted:
                logged = "SessionStart"
                hk.want_refresh = selector.index(hk).stale()
                texts.append(context(hk.event("SessionStart", dict(h, hook_event_name="SessionStart", source="compact"), st)))
            if ev == "SessionStart":                        # the same conversation again is a resume
                source = "resume" if "work" in st else "startup"
                hk.want_refresh = selector.index(hk).stale()
                texts.append(context(hk.event("SessionStart", dict(h, hook_event_name="SessionStart", source=source), st)))
            elif not sub_ctx and d.get("invocationNum") == 0 and d.get("lastUserInput"):
                before, again = st.get("agy_prompt"), repeated(st, str(d["lastUserInput"]), newest)
                if st.get("agy_prompt") != before:
                    hk.dirty = True
                if not again:
                    logged = "UserPromptSubmit"                 # the first model call of a turn: the user's prompt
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
