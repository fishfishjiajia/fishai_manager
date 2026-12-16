"""Parsing of Antigravity CLI (``agy``) transcripts and annotation files.

Each AGY conversation lives under ``~/.gemini/antigravity-cli/brain/<id>/`` with
JSONL step logs at ``.system_generated/logs/transcript.jsonl`` (compact) and
``transcript_full.jsonl`` (untruncated).

Step record types observed in AGY transcripts:

* ``USER_INPUT``       - user prompt (typically wrapped in ``<USER_REQUEST>``)
* ``PLANNER_RESPONSE`` - model turn with ``thinking``, ``content``, ``tool_calls``,
                         ``model``, and token usage counts
* ``GENERIC``          - tool execution result following ``PLANNER_RESPONSE``
* ``CHECKPOINT``       - context compaction summary
* ``SYSTEM_MESSAGE``   - system notifications injected into the session
"""
from __future__ import annotations

import collections
import json
import re

from . import parsing

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_STRIP_BLOCKS_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_REMINDER)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_REMINDER)>",
    re.S,
)
_STEP_TIMING_RE = re.compile(r"^Created At: [^\n]*\n(?:Completed At: [^\n]*\n)?")
_PBTXT_STR_RE = re.compile(r'^([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*"((?:[^"\\]|\\.)*)"\s*$')
_PBTXT_BOOL_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*(true|false)\s*$")
_PBTXT_ESC_RE = re.compile(r'\\([abfnrtv\\"\'?]|[0-7]{1,3}|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4})')

_ESC_MAP = {
    "a": "\a", "b": "\b", "f": "\f", "n": "\n",
    "r": "\r", "t": "\t", "v": "\v", "\\": "\\",
    '"': '"', "'": "'", "?": "?",
}

_SUMMARY_KEYS = (
    "toolSummary", "tool_summary", "description", "CommandLine", "command",
    "Path", "file_path", "AbsolutePath", "TargetFile", "DirectoryPath",
    "SearchPath", "query", "url", "Prompt", "prompt", "pattern", "Role",
    "Message", "path",
)


# ------------------------------------------------------------------ pbtxt annotations

def _unescape_pbtxt(raw):
    """Decode protobuf text-format string escapes (preserving raw UTF-8 chars)."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] != "\\" or i + 1 >= n:
            out.extend(raw[i].encode("utf-8"))
            i += 1
            continue
        m = _PBTXT_ESC_RE.match(raw, i)
        if not m:
            out.extend(raw[i].encode("utf-8"))
            i += 1
            continue
        tok = m.group(1)
        if tok in _ESC_MAP:
            out.extend(_ESC_MAP[tok].encode("utf-8"))
        elif tok.startswith("x"):
            out.append(int(tok[1:], 16))
        elif tok.startswith("u"):
            out.extend(chr(int(tok[1:], 16)).encode("utf-8"))
        else:
            out.append(int(tok, 8) & 0xFF)
        i = m.end()
    return out.decode("utf-8", "replace")


def _escape_pbtxt(text):
    """Encode a string for protobuf text format, keeping UTF-8 readable."""
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    text = text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return '"%s"' % text


def parse_pbtxt_annotations(text):
    """Parse ``annotations/<id>.pbtxt`` into a plain dict."""
    result = {"title": None, "tags": [], "archived": False, "pinned": False, "starred": False}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _PBTXT_STR_RE.match(line)
        if m:
            key, val = m.group(1), _unescape_pbtxt(m.group(2))
            if key == "title":
                result["title"] = val or None
            elif key == "tags":
                if val:
                    result["tags"].append(val)
            continue
        m = _PBTXT_BOOL_RE.match(line)
        if m:
            key, val = m.group(1), m.group(2) == "true"
            if key in ("archived", "pinned", "starred"):
                result[key] = val
    return result


def update_pbtxt_annotations(text, *, title=..., tags=...):
    """Update ``title`` and/or ``tags`` in a pbtxt string while preserving other lines."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    kept = []
    for ln in lines:
        s = ln.strip()
        m = _PBTXT_STR_RE.match(s)
        key = m.group(1) if m else None
        if title is not ... and key == "title":
            continue
        if tags is not ... and key == "tags":
            continue
        kept.append(ln)
    if title is not ... and title:
        kept.insert(0, "title:%s" % _escape_pbtxt(title))
    if tags is not ...:
        for t in tags:
            if t:
                kept.append("tags:%s" % _escape_pbtxt(t))
    return ("\n".join(kept) + "\n") if kept else ""


# ------------------------------------------------------------------ record helpers

def iter_records(path):
    """Yield every JSON object in an AGY transcript JSONL file."""
    with open(path, "rb") as fh:
        for raw in fh:
            raw = raw.strip(b" \t\r\n\x00")
            if not raw.startswith(b"{"):
                continue
            try:
                rec = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def step_uuid(rec):
    idx = rec.get("step_index")
    return ("step-%s" % idx) if idx is not None else None


def _extract_user_text(rec):
    """Return ``(text, is_meta)`` for a ``USER_INPUT`` record."""
    content = rec.get("content")
    if not isinstance(content, str) or not content.strip():
        return "", True
    m = _USER_REQ_RE.search(content)
    if m:
        return m.group(1).strip(), rec.get("source") not in ("USER_EXPLICIT", None)
    cleaned = _STRIP_BLOCKS_RE.sub("", content).strip()
    is_meta = rec.get("source") != "USER_EXPLICIT" or cleaned.startswith("<")
    return cleaned or content.strip(), is_meta


def _unwrap_arg(val):
    """Unwrap double-JSON-encoded string arguments seen in AGY tool_calls."""
    if not isinstance(val, str):
        return val
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or
                        (s[0] == "{" and s[-1] == "}") or
                        (s[0] == "[" and s[-1] == "]")):
        try:
            return json.loads(s)
        except ValueError:
            return val
    if s in ("true", "false", "null"):
        try:
            return json.loads(s)
        except ValueError:
            return val
    if re.match(r"^-?\d+(?:\.\d+)?$", s):
        try:
            return json.loads(s)
        except ValueError:
            return val
    return val


def _clean_args(args):
    if not isinstance(args, dict):
        return args
    return {k: _unwrap_arg(v) for k, v in args.items()}


def _tool_summary(name, args):
    if not isinstance(args, dict):
        return ""
    lower_map = {k.lower(): v for k, v in args.items()}
    for key in _SUMMARY_KEYS:
        val = args.get(key) if key in args else lower_map.get(key.lower())
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())[:160]
    for val in args.values():
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())[:160]
    return ""


def _tool_result_text(rec):
    content = rec.get("content")
    if isinstance(content, str):
        text = _STEP_TIMING_RE.sub("", content, count=1)
        text = parsing.strip_ansi(text)
    else:
        text = ""
    err = rec.get("error")
    if err:
        err_s = err if isinstance(err, str) else json.dumps(err, ensure_ascii=False)
        text = (text + "\n" + err_s).strip() if text else err_s
    if not text and rec.get("media"):
        text = "[媒体内容]"
    return text


def _is_tool_error(rec):
    if rec.get("error"):
        return True
    ec = rec.get("exit_code")
    if isinstance(ec, int) and ec != 0:
        return True
    status = rec.get("status")
    if isinstance(status, str) and status.upper() in ("ERROR", "FAILED", "CANCELLED"):
        return True
    return False


# ------------------------------------------------------------------ summarize

def summarize(path):
    """Collect list-view metadata for one AGY transcript in a single pass."""
    info = {
        "custom_title": None, "ai_title": None, "summary": None, "tag": None,
        "first_prompt": None, "first_command": None, "last_prompt": None,
        "prompts": 0, "messages": 0, "tool_calls": 0, "compactions": 0,
        "created": None, "updated": None, "cwd": None, "git_branch": None,
        "version": None, "cost": None, "models": [],
        "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
    }
    models = []
    for rec in iter_records(path):
        rtype = rec.get("type")
        ts = rec.get("created_at")
        if isinstance(ts, str) and ts:
            if info["created"] is None or ts < info["created"]:
                info["created"] = ts
            if info["updated"] is None or ts > info["updated"]:
                info["updated"] = ts
        for tk in ("input_tokens", "cache_read_tokens", "output_tokens"):
            val = rec.get(tk)
            if isinstance(val, int) and val > 0:
                info[tk] += val
        if rtype == "USER_INPUT":
            text, is_meta = _extract_user_text(rec)
            if text and not is_meta:
                if text.startswith("/"):
                    info["messages"] += 1
                    if info["first_command"] is None:
                        info["first_command"] = text[:200]
                else:
                    info["prompts"] += 1
                    info["messages"] += 1
                    if info["first_prompt"] is None:
                        info["first_prompt"] = text[:500]
                    info["last_prompt"] = text[:500]
        elif rtype == "PLANNER_RESPONSE":
            info["messages"] += 1
            model = rec.get("model")
            if isinstance(model, str) and model and model not in models:
                models.append(model)
            tcs = rec.get("tool_calls")
            if isinstance(tcs, list):
                info["tool_calls"] += len(tcs)
        elif rtype == "CHECKPOINT":
            info["compactions"] += 1
    info["models"] = models
    return info


# ------------------------------------------------------------------ transcript

def load_transcript(path):
    """Build the list of display messages for the web viewer."""
    messages = []
    pending_tools = collections.deque()

    for rec in iter_records(path):
        rtype = rec.get("type")
        uid = step_uuid(rec)
        ts = rec.get("created_at")
        uuids = [uid] if uid else []

        if rtype == "USER_INPUT":
            pending_tools.clear()
            text, is_meta = _extract_user_text(rec)
            if not text:
                continue
            if not is_meta and text.startswith("/") and "\n" not in text:
                blocks = [{"t": "command", "text": text}]
            else:
                blocks = [{"t": "text", "text": text}]
            messages.append({
                "kind": "user", "uuid": uid, "uuids": uuids, "ts": ts,
                "blocks": blocks, "meta": is_meta, "sidechain": False,
            })

        elif rtype == "PLANNER_RESPONSE":
            pending_tools.clear()
            blocks = []
            thinking = rec.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                blocks.append({"t": "thinking", "text": thinking.strip()})
            content = rec.get("content")
            if isinstance(content, str) and content.strip():
                blocks.append({"t": "text", "text": content})
            tcs = rec.get("tool_calls")
            if isinstance(tcs, list):
                for i, tc in enumerate(tcs):
                    if not isinstance(tc, dict):
                        continue
                    name = tc.get("name") or "?"
                    args = _clean_args(tc.get("args"))
                    raw = json.dumps(args, ensure_ascii=False, indent=2) if args is not None else "{}"
                    raw, cut = parsing._truncate(raw, parsing.TOOL_INPUT_LIMIT)
                    block = {
                        "t": "tool",
                        "id": "%s:%d" % (uid or "step", i),
                        "name": name,
                        "summary": _tool_summary(name, args),
                        "input": raw,
                        "input_truncated": cut,
                        "result": None,
                    }
                    blocks.append(block)
                    pending_tools.append(block)
            if not blocks:
                continue
            messages.append({
                "kind": "assistant", "uuid": uid, "uuids": uuids, "ts": ts,
                "model": rec.get("model") or None, "blocks": blocks,
                "sidechain": False, "error": _is_tool_error(rec),
            })

        elif rtype == "GENERIC":
            text = _tool_result_text(rec)
            truncated_fields = rec.get("truncated_fields") or []
            text, cut = parsing._truncate(text, parsing.TOOL_TEXT_LIMIT)
            was_cut = cut or ("content" in truncated_fields)
            result = {
                "text": text, "truncated": was_cut, "uuid": uid,
                "error": _is_tool_error(rec),
            }
            if pending_tools:
                pending_tools.popleft()["result"] = result
            elif text:
                messages.append({
                    "kind": "system", "uuid": uid, "uuids": uuids, "ts": ts,
                    "blocks": [{"t": "output", "text": text}],
                    "meta": False, "sidechain": False,
                })

        elif rtype == "CHECKPOINT":
            pending_tools.clear()
            messages.append({
                "kind": "divider", "text": "会话已压缩 (Checkpoint)",
                "meta": False, "uuid": uid, "uuids": uuids, "ts": ts,
            })
            content = rec.get("content")
            if isinstance(content, str) and content.strip():
                messages.append({
                    "kind": "summary", "uuid": uid, "uuids": uuids, "ts": ts,
                    "blocks": [{"t": "text", "text": content}],
                    "meta": False, "sidechain": False,
                })

        elif rtype == "SYSTEM_MESSAGE":
            content = rec.get("content")
            if isinstance(content, str) and content.strip():
                text, _ = parsing._truncate(content.strip(), 2000)
                messages.append({
                    "kind": "note", "text": text, "meta": True,
                    "uuid": uid, "uuids": uuids, "ts": ts,
                })

    return messages


def find_record(path, uuid):
    """Find a record by ``step-<index>``, preferring ``transcript_full.jsonl``."""
    m = re.match(r"^step-(\d+)$", str(uuid or ""))
    if not m:
        return None
    target = int(m.group(1))
    full = path.with_name("transcript_full.jsonl")
    src = full if full.is_file() else path
    for rec in iter_records(src):
        if rec.get("step_index") == target:
            return rec
    if src != path and path.is_file():
        for rec in iter_records(path):
            if rec.get("step_index") == target:
                return rec
    return None


def searchable_texts(rec, deep):
    """Yield ``(role, text)`` pairs from an AGY record for full-text search."""
    rtype = rec.get("type")
    if rtype == "USER_INPUT":
        text, is_meta = _extract_user_text(rec)
        if text and not is_meta:
            yield "user", text
    elif rtype == "PLANNER_RESPONSE":
        content = rec.get("content")
        if isinstance(content, str) and content:
            yield "assistant", content
        if deep:
            thinking = rec.get("thinking")
            if isinstance(thinking, str) and thinking:
                yield "thinking", thinking
            tcs = rec.get("tool_calls")
            if isinstance(tcs, list) and tcs:
                yield "tool", json.dumps(tcs, ensure_ascii=False)
    elif rtype == "GENERIC" and deep:
        text = _tool_result_text(rec)
        if text:
            yield "tool", text
