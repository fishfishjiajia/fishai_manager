"""Builds a small fake ``.claude`` directory for tests."""
import json
import os
import time
from pathlib import Path

PROJECT = "-home-user-proj"
CWD = "/home/user/proj"
SID_A = "11111111-1111-4111-8111-111111111111"   # normal session with tools + subagent
SID_B = "22222222-2222-4222-8222-222222222222"   # empty session (only /clear)
SID_RUN = "33333333-3333-4333-8333-333333333333"  # "running" session
ORPHAN = "99999999-9999-4999-8999-999999999999"


def _rec(**kw):
    base = {"sessionId": kw.get("sessionId", SID_A), "cwd": CWD, "gitBranch": "main", "version": "2.1.0",
            "isSidechain": False, "userType": "external"}
    base.update(kw)
    return base


def session_a():
    return [
        _rec(type="user", uuid="u-meta-0001", isMeta=True, timestamp="2026-01-01T10:00:00.000Z",
             message={"role": "user", "content": "<local-command-caveat>Caveat</local-command-caveat>"}),
        _rec(type="user", uuid="u-0000-0001", timestamp="2026-01-01T10:00:01.000Z",
             message={"role": "user", "content": "请帮我分析 Softmax 的瓶颈"}),
        {"type": "api-request-blob", "hash": "x", "message": {"content": "Softmax huge blob"}},
        _rec(type="assistant", uuid="a-0000-0001", timestamp="2026-01-01T10:00:02.000Z",
             message={"id": "msg_1", "model": "claude-opus-5-5", "role": "assistant",
                      "content": [{"type": "thinking", "thinking": "Think about softmax", "signature": "s"}]}),
        _rec(type="assistant", uuid="a-0000-0002", timestamp="2026-01-01T10:00:03.000Z",
             message={"id": "msg_1", "model": "claude-opus-5-5", "role": "assistant",
                      "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
                                   "input": {"command": "ls -la", "description": "List files"}}]}),
        _rec(type="user", uuid="u-0000-0002", timestamp="2026-01-01T10:00:04.000Z",
             message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                                    "content": "file_a\nfile_b " + "x" * 7000}]}),
        _rec(type="assistant", uuid="a-0000-0003", timestamp="2026-01-01T10:00:05.000Z",
             message={"id": "msg_2", "model": "claude-opus-5-5", "role": "assistant",
                      "content": [{"type": "tool_use", "id": "toolu_2", "name": "Agent",
                                   "input": {"description": "Research softmax", "prompt": "go"}}]}),
        _rec(type="user", uuid="u-0000-0003", timestamp="2026-01-01T10:00:06.000Z",
             message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_2",
                                                    "content": [{"type": "text", "text": "agent done"}],
                                                    "is_error": True}]}),
        _rec(type="assistant", uuid="a-0000-0004", timestamp="2026-01-01T10:00:07.000Z",
             message={"id": "msg_3", "model": "claude-opus-5-5", "role": "assistant",
                      "content": [{"type": "text", "text": "结论：**Softmax** 的 exp 是瓶颈。"}]}),
        _rec(type="system", subtype="compact_boundary", uuid="s-0000-0001", content="Conversation compacted",
             timestamp="2026-01-01T10:00:08.000Z", compactMetadata={"trigger": "manual"}),
        _rec(type="user", uuid="u-0000-0004", timestamp="2026-01-01T10:00:09.000Z",
             message={"role": "user", "content": "<command-name>/effort</command-name>\n"
                                                 "<command-message>effort</command-message>\n"
                                                 "<command-args>high</command-args>"}),
        _rec(type="user", uuid="u-0000-0005", timestamp="2026-01-01T10:00:10.000Z",
             message={"role": "user", "content": "<local-command-stdout>\x1b[1mSet effort\x1b[22m</local-command-stdout>"}),
        {"type": "ai-title", "aiTitle": "Softmax 瓶颈分析", "sessionId": SID_A},
        {"type": "cost-state", "sessionId": SID_A, "totalCostUSD": 1.25},
    ]


def session_b():
    return [
        _rec(type="user", uuid="b-0000-0001", sessionId=SID_B, timestamp="2025-01-01T10:00:00.000Z",
             message={"role": "user", "content": "<command-name>/clear</command-name>\n"
                                                 "<command-message>clear</command-message>\n"
                                                 "<command-args></command-args>"}),
    ]


def session_run():
    return [
        _rec(type="user", uuid="r-0000-0001", sessionId=SID_RUN, timestamp="2026-01-02T10:00:00.000Z",
             message={"role": "user", "content": "running prompt"}),
    ]


def write_jsonl(path, records, corrupt=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        for i, r in enumerate(records):
            fh.write(json.dumps(r, ensure_ascii=False).encode("utf-8") + b"\n")
            if corrupt and i == 1:
                fh.write(b"\x00" * 32 + b"\n")  # torn write, as seen in real transcripts


def build(root):
    root = Path(root)
    pdir = root / "projects" / PROJECT
    write_jsonl(pdir / (SID_A + ".jsonl"), session_a(), corrupt=True)
    write_jsonl(pdir / (SID_B + ".jsonl"), session_b())
    write_jsonl(pdir / (SID_RUN + ".jsonl"), session_run())
    sub = pdir / SID_A / "subagents"
    write_jsonl(sub / "agent-abc123.jsonl", [
        _rec(type="user", uuid="g-0000-0001", isSidechain=True, timestamp="2026-01-01T10:00:05.500Z",
             message={"role": "user", "content": "go"}),
        _rec(type="assistant", uuid="g-0000-0002", isSidechain=True, timestamp="2026-01-01T10:00:05.600Z",
             message={"id": "msg_g", "model": "claude-opus-5-5", "role": "assistant",
                      "content": [{"type": "text", "text": "subagent answer"}]}),
    ])
    (sub / "agent-abc123.meta.json").write_text(json.dumps(
        {"agentType": "general-purpose", "description": "Research softmax", "toolUseId": "toolu_2"}))
    (pdir / SID_A / "tool-results").mkdir(parents=True)
    (pdir / SID_A / "tool-results" / "x.txt").write_text("tool output")
    (pdir / "memory").mkdir()
    (pdir / "memory" / "MEMORY.md").write_text("# Memory\n- note\n", encoding="utf-8")
    for base in ("file-history", "session-env"):
        (root / base / SID_A).mkdir(parents=True)
        (root / base / SID_A / "f@v1").write_text("snapshot")
        old = root / base / ORPHAN
        old.mkdir(parents=True)
        (old / "data").write_text("orphan data")
        past = time.time() - 7200
        os.utime(old, (past, past))
    (root / "sessions").mkdir()
    (root / "sessions" / "123.json").write_text(json.dumps(
        {"pid": os.getpid(), "sessionId": SID_RUN, "cwd": CWD, "status": "busy"}))
    (root / "sessions" / "999999.json").write_text(json.dumps(
        {"pid": 2 ** 22 + 12345, "sessionId": SID_A, "status": "idle"}))  # dead pid
    (root / "settings.json").write_text('{"model": "opus"}', encoding="utf-8")
    (root / "CLAUDE.md").write_text("global rules\n", encoding="utf-8")
    return root
