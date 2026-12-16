"""Parsing of Claude Code session transcripts (``projects/<project>/<session>.jsonl``).

Each line of a transcript is one JSON record. The record types that matter here:

* ``user`` / ``assistant``   - conversation messages (assistant messages are split
                               into one record per content block, sharing ``message.id``)
* ``system``                 - compact boundaries, local command output, warnings ...
* ``custom-title``           - title set via ``/rename``          (last one wins)
* ``ai-title``               - title generated automatically       (last one wins)
* ``tag``                    - session tag                         (last one wins)
* ``summary``                - title used by older CLI versions
* ``cost-state``             - accumulated cost
* ``api-request*``           - request caches; large and irrelevant, skipped fast
"""
from __future__ import annotations

import json
import re

_SKIP_PREFIXES = (b'{"type":"api-request', b'{"type": "api-request')
_STRIP_BYTES = b" \t\r\n\x00"

TOOL_TEXT_LIMIT = 6000
TOOL_INPUT_LIMIT = 6000

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_TAG_RE = re.compile(r"<([a-z][a-z-]*)>(.*?)</\1>", re.S)
_META_PREFIXES = ("<local-command-caveat>", "<system-reminder>")


def iter_records(path):
    """Yield every JSON object in a transcript, tolerating corrupted lines."""
    with open(path, "rb") as fh:
        for raw in fh:
            if raw.startswith(_SKIP_PREFIXES):
                continue
            raw = raw.strip(_STRIP_BYTES)
            if not raw.startswith(b"{"):
                continue
            try:
                rec = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def strip_ansi(text):
    return _ANSI_RE.sub("", text)


def _tags(text):
    return {m.group(1): m.group(2) for m in _TAG_RE.finditer(text)}


def classify_user_text(text):
    """Turn the string content of a user record into display blocks.

    Claude Code wraps slash commands, ``!`` shell commands and their output in
    pseudo-XML tags; these become ``command`` / ``output`` blocks.
    """
    stripped = text.lstrip()
    if stripped.startswith(_META_PREFIXES):
        return []
    if "<command-name>" in text or "<bash-input>" in text or "<local-command-std" in text \
            or "<bash-std" in text or "<task-notification>" in text:
        tags = _tags(text)
        blocks = []
        if "command-name" in tags:
            cmd = tags["command-name"].strip()
            args = tags.get("command-args", "").strip()
            blocks.append({"t": "command", "text": (cmd + " " + args).strip()})
        if "bash-input" in tags:
            blocks.append({"t": "command", "text": "! " + tags["bash-input"].strip()})
        out = []
        for key in ("local-command-stdout", "local-command-stderr", "bash-stdout", "bash-stderr"):
            val = strip_ansi(tags.get(key, "")).strip()
            if val:
                out.append(val)
        if out:
            blocks.append({"t": "output", "text": "\n".join(out)})
        if "task-notification" in tags:
            inner = _tags(tags["task-notification"])
            summary = inner.get("summary") or inner.get("status") or "任务通知"
            blocks.append({"t": "note", "text": summary.strip()})
        if blocks or tags:
            return blocks
    return [{"t": "text", "text": text}]


def prompt_of(rec):
    """Return ``(kind, text)`` for a user record: kind is ``prompt``, ``command`` or None."""
    if rec.get("isMeta") or rec.get("isCompactSummary") or rec.get("isSidechain"):
        return None, None
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        if not texts:
            return None, None  # tool results only
    else:
        return None, None
    for text in texts:
        for block in classify_user_text(text):
            if block["t"] == "text" and block["text"].strip():
                return "prompt", block["text"].strip()
            if block["t"] == "command":
                return "command", block["text"]
    return None, None


def summarize(path):
    """Collect list-view metadata for one transcript in a single pass."""
    info = {
        "custom_title": None, "ai_title": None, "summary": None, "tag": None,
        "first_prompt": None, "first_command": None, "last_prompt": None,
        "prompts": 0, "messages": 0, "tool_calls": 0, "compactions": 0,
        "created": None, "updated": None, "cwd": None, "git_branch": None,
        "version": None, "cost": None, "models": [],
    }
    models = []
    last_msg_id = None
    for rec in iter_records(path):
        rtype = rec.get("type")
        ts = rec.get("timestamp")
        if isinstance(ts, str) and rtype in ("user", "assistant", "system", "attachment"):
            if info["created"] is None or ts < info["created"]:
                info["created"] = ts
            if info["updated"] is None or ts > info["updated"]:
                info["updated"] = ts
        if rtype == "user":
            if info["cwd"] is None and rec.get("cwd"):
                info["cwd"] = rec.get("cwd")
                info["git_branch"] = rec.get("gitBranch")
            if rec.get("version"):
                info["version"] = rec["version"]
            kind, text = prompt_of(rec)
            if kind == "prompt":
                info["prompts"] += 1
                info["messages"] += 1
                if info["first_prompt"] is None:
                    info["first_prompt"] = text[:500]
                info["last_prompt"] = text[:500]
            elif kind == "command":
                info["messages"] += 1
                if info["first_command"] is None:
                    info["first_command"] = text[:200]
        elif rtype == "assistant":
            if rec.get("isSidechain"):
                continue
            msg = rec.get("message") or {}
            mid = msg.get("id")
            if mid is None or mid != last_msg_id:
                info["messages"] += 1
            last_msg_id = mid
            model = msg.get("model")
            if model and model != "<synthetic>" and model not in models:
                models.append(model)
            content = msg.get("content")
            if isinstance(content, list):
                info["tool_calls"] += sum(1 for b in content
                                          if isinstance(b, dict) and b.get("type") == "tool_use")
        elif rtype == "custom-title":
            info["custom_title"] = rec.get("customTitle") or None
        elif rtype == "ai-title":
            info["ai_title"] = rec.get("aiTitle") or None
        elif rtype == "tag":
            info["tag"] = rec.get("tag") or None
        elif rtype == "summary":
            info["summary"] = rec.get("summary") or None
        elif rtype == "cost-state":
            cost = rec.get("totalCostUSD")
            if isinstance(cost, (int, float)):
                info["cost"] = cost
        elif rtype == "system" and rec.get("subtype") == "compact_boundary":
            info["compactions"] += 1
    info["models"] = models
    return info


def display_title(info):
    for key in ("custom_title", "ai_title", "summary", "first_prompt", "first_command"):
        val = info.get(key)
        if val:
            val = " ".join(val.split())
            return val[:120]
    return ""


# --------------------------------------------------------------------------- transcript

def _truncate(text, limit):
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _tool_summary(name, inp):
    if not isinstance(inp, dict):
        return ""
    for key in ("description", "command", "file_path", "notebook_path", "pattern", "url",
                "query", "prompt", "skill", "path"):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())[:160]
    for val in inp.values():
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())[:160]
    return ""


def _result_text(content):
    if isinstance(content, str):
        return content
    parts = []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif block.get("type") == "image":
                parts.append("[图片]")
            else:
                parts.append("[%s]" % block.get("type"))
    return "\n".join(parts)


def _assistant_blocks(content):
    blocks = []
    if isinstance(content, str):
        return [{"t": "text", "text": content}]
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        btype = b.get("type")
        if btype == "text" and b.get("text", "").strip():
            blocks.append({"t": "text", "text": b["text"]})
        elif btype == "thinking":
            text = b.get("thinking") or ""
            if text.strip():
                blocks.append({"t": "thinking", "text": text})
        elif btype == "redacted_thinking":
            continue
        elif btype in ("tool_use", "server_tool_use"):
            inp = b.get("input")
            raw = json.dumps(inp, ensure_ascii=False, indent=2)
            raw, cut = _truncate(raw, TOOL_INPUT_LIMIT)
            blocks.append({"t": "tool", "id": b.get("id"), "name": b.get("name", "?"),
                           "summary": _tool_summary(b.get("name"), inp),
                           "input": raw, "input_truncated": cut, "result": None})
    return blocks


def _system_message(rec):
    sub = rec.get("subtype")
    content = rec.get("content")
    content = strip_ansi(content) if isinstance(content, str) else ""
    if sub == "compact_boundary":
        meta = rec.get("compactMetadata") or {}
        text = "会话已压缩"
        if meta.get("trigger"):
            text += " (%s)" % meta["trigger"]
        return {"kind": "divider", "text": text, "meta": False}
    if sub == "local_command":
        blocks = classify_user_text(content) if content else []
        blocks = [b for b in blocks if b.get("text")]
        if not blocks:
            return None
        return {"kind": "system", "blocks": blocks, "meta": False}
    if sub == "turn_duration":
        ms = rec.get("durationMs") or 0
        return {"kind": "note", "text": "本轮耗时 %.1f 秒" % (ms / 1000.0), "meta": True}
    if sub == "away_summary":
        return {"kind": "note", "text": "回顾: " + content, "meta": False}
    if content:
        level = rec.get("level") or "info"
        return {"kind": "note", "text": content, "level": level, "meta": level == "info"}
    return None


def load_transcript(path):
    """Build the list of display messages for the web viewer.

    Consecutive assistant records sharing a ``message.id`` are merged, and each
    ``tool_result`` is attached to the ``tool_use`` it answers.
    """
    messages = []
    tools = {}
    for rec in iter_records(path):
        rtype = rec.get("type")
        uuid = rec.get("uuid")
        ts = rec.get("timestamp")
        side = bool(rec.get("isSidechain"))
        if rtype == "assistant":
            msg = rec.get("message") or {}
            blocks = _assistant_blocks(msg.get("content"))
            mid = msg.get("id")
            last = messages[-1] if messages else None
            if last and last["kind"] == "assistant" and mid and last.get("_mid") == mid:
                last["blocks"].extend(blocks)
                if uuid:
                    last["uuids"].append(uuid)
            else:
                model = msg.get("model")
                messages.append({"kind": "assistant", "_mid": mid, "uuid": uuid,
                                 "uuids": [uuid] if uuid else [], "ts": ts,
                                 "model": model if model != "<synthetic>" else None,
                                 "blocks": blocks, "sidechain": side,
                                 "error": bool(rec.get("isApiErrorMessage"))})
            for b in blocks:
                if b["t"] == "tool" and b.get("id"):
                    tools[b["id"]] = b
        elif rtype == "user":
            msg = rec.get("message") or {}
            content = msg.get("content")
            is_meta = bool(rec.get("isMeta"))
            blocks = []
            if isinstance(content, str):
                blocks = classify_user_text(content)
                if not blocks:
                    is_meta = True
                    blocks = [{"t": "text", "text": content}]
            elif isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    btype = b.get("type")
                    if btype == "tool_result":
                        text, cut = _truncate(strip_ansi(_result_text(b.get("content"))),
                                              TOOL_TEXT_LIMIT)
                        result = {"text": text, "truncated": cut, "uuid": uuid,
                                  "error": bool(b.get("is_error"))}
                        target = tools.get(b.get("tool_use_id"))
                        if target is not None:
                            target["result"] = result
                        else:
                            blocks.append({"t": "output", "text": text})
                    elif btype == "text":
                        blocks.extend(classify_user_text(b.get("text", "")))
                    elif btype == "image":
                        blocks.append({"t": "image"})
            if not blocks:
                continue
            kind = "summary" if rec.get("isCompactSummary") else "user"
            messages.append({"kind": kind, "uuid": uuid, "uuids": [uuid] if uuid else [],
                             "ts": ts, "blocks": blocks, "meta": is_meta, "sidechain": side})
        elif rtype == "system":
            item = _system_message(rec)
            if item:
                item.update({"uuid": uuid, "uuids": [uuid] if uuid else [], "ts": ts})
                messages.append(item)
        elif rtype == "summary" and rec.get("summary"):
            messages.append({"kind": "note", "text": "摘要: " + rec["summary"], "meta": True,
                             "uuid": None, "uuids": [], "ts": None})
    for m in messages:
        m.pop("_mid", None)
    return messages


def find_record(path, uuid):
    with open(path, "rb") as fh:
        needle = uuid.encode("utf-8")
        for raw in fh:
            if needle not in raw:
                continue
            raw = raw.strip(_STRIP_BYTES)
            try:
                rec = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("uuid") == uuid:
                return rec
    return None


# --------------------------------------------------------------------------- export / search

def to_markdown(title, meta, messages, include_thinking=False, include_tools=True,
                assistant_name="Claude"):
    lines = ["# " + (title or (assistant_name + " 会话")), ""]
    for key, val in meta:
        if val:
            lines.append("- **%s**: %s" % (key, val))
    lines.append("")
    for m in messages:
        if m.get("meta"):
            continue
        kind = m["kind"]
        if kind in ("divider", "note"):
            lines += ["---", "*%s*" % m["text"], ""]
            continue
        head = {"user": "## 用户", "assistant": "## " + assistant_name, "summary": "## 压缩摘要",
                "system": "## 命令"}.get(kind, "## " + kind)
        if m.get("ts"):
            head += "  <sub>%s</sub>" % m["ts"]
        body = []
        for b in m.get("blocks", []):
            t = b["t"]
            if t == "text":
                body += [b["text"], ""]
            elif t == "thinking" and include_thinking:
                body += ["> **思考**", ">"] + ["> " + ln for ln in b["text"].splitlines()] + [""]
            elif t == "command":
                body += ["`%s`" % b["text"], ""]
            elif t == "output":
                body += ["```", b["text"], "```", ""]
            elif t == "note":
                body += ["*%s*" % b["text"], ""]
            elif t == "tool" and include_tools:
                body.append("- 🔧 **%s** %s" % (b["name"], ("`%s`" % b["summary"]) if b["summary"] else ""))
        if body:
            lines += [head, ""] + body
    return "\n".join(lines).rstrip() + "\n"


def searchable_texts(rec, deep):
    """Yield ``(role, text)`` pairs of a record that a full-text search should look at."""
    rtype = rec.get("type")
    content = (rec.get("message") or {}).get("content")
    if rtype == "user":
        if rec.get("isMeta"):
            return
        if isinstance(content, str):
            if not content.lstrip().startswith(_META_PREFIXES):
                yield "user", content
        elif isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    yield "user", b.get("text", "")
                elif deep and b.get("type") == "tool_result":
                    yield "tool", _result_text(b.get("content"))
    elif rtype == "assistant" and isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            btype = b.get("type")
            if btype == "text":
                yield "assistant", b.get("text", "")
            elif deep and btype == "thinking":
                yield "thinking", b.get("thinking", "")
            elif deep and btype == "tool_use":
                yield "tool", json.dumps(b.get("input"), ensure_ascii=False)


def snippet(text, pos, length, before=60, after=140):
    start = max(0, pos - before)
    end = min(len(text), pos + length + after)
    piece = " ".join(text[start:end].split())
    return ("…" if start > 0 else "") + piece + ("…" if end < len(text) else "")
