import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures as fx  # noqa: E402
from claude_manager import parsing  # noqa: E402
from claude_manager.store import Store, StoreError, sanitize_path, guess_project_path  # noqa: E402


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cm-test-"))
        self.root = fx.build(self.tmp / "claude")
        self.store = Store(self.root, self.tmp / "data")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sessions(self):
        return {s["id"]: s for s in self.store.list_sessions()}

    def test_list_sessions_and_titles(self):
        ss = self.sessions()
        self.assertEqual(set(ss), {fx.SID_A, fx.SID_B, fx.SID_RUN})
        a = ss[fx.SID_A]
        self.assertEqual(a["title"], "Softmax 瓶颈分析")
        self.assertEqual(a["first_prompt"], "请帮我分析 Softmax 的瓶颈")
        self.assertEqual(a["prompts"], 1)
        self.assertEqual(a["tool_calls"], 2)
        self.assertEqual(a["cost"], 1.25)
        self.assertEqual(a["models"], ["claude-opus-5-5"])
        self.assertEqual(a["compactions"], 1)
        self.assertEqual(a["subagents"], 1)
        self.assertIsNone(a["running"], "dead pid must not count as running")
        self.assertEqual(ss[fx.SID_B]["prompts"], 0)
        self.assertEqual(ss[fx.SID_B]["title"], "/clear")
        self.assertEqual(ss[fx.SID_RUN]["running"]["pid"], os.getpid())
        self.assertIn("claude --resume " + fx.SID_A, a["resume"][0]["command"])

    def test_projects(self):
        ps = self.store.list_projects()
        self.assertEqual(len(ps), 1)
        self.assertEqual(ps[0]["path"], fx.CWD)
        self.assertEqual(ps[0]["sessions"], 3)
        self.assertEqual(ps[0]["running"], 1)
        self.assertEqual(ps[0]["memory_files"], 1)

    def test_transcript(self):
        msgs = self.store.transcript(fx.PROJECT, fx.SID_A)
        kinds = [m["kind"] for m in msgs]
        self.assertEqual(kinds, ["user", "user", "assistant", "assistant", "assistant", "divider", "user", "user"])
        self.assertTrue(msgs[0]["meta"])
        merged = msgs[2]
        self.assertEqual([b["t"] for b in merged["blocks"]], ["thinking", "tool"])
        self.assertEqual(merged["uuids"], ["a-0000-0001", "a-0000-0002"])
        tool = merged["blocks"][1]
        self.assertEqual(tool["summary"], "List files")
        self.assertTrue(tool["result"]["truncated"])
        self.assertEqual(tool["result"]["uuid"], "u-0000-0002")
        self.assertTrue(msgs[3]["blocks"][0]["result"]["error"])
        self.assertEqual(msgs[6]["blocks"], [{"t": "command", "text": "/effort high"}])
        self.assertEqual(msgs[7]["blocks"], [{"t": "output", "text": "Set effort"}])

    def test_subagent_transcript(self):
        detail = self.store.session_detail(fx.PROJECT, fx.SID_A, "agent-abc123")
        self.assertEqual(detail["session"]["subagent_list"][0]["tool_use_id"], "toolu_2")
        self.assertEqual(detail["messages"][-1]["blocks"][0]["text"], "subagent answer")

    def test_rename_and_tag_are_cli_compatible(self):
        self.store.rename(fx.PROJECT, fx.SID_A, "  新的   标题 ")
        self.store.set_tag(fx.PROJECT, fx.SID_A, "lpu")
        lines = (self.root / "projects" / fx.PROJECT / (fx.SID_A + ".jsonl")).read_bytes().splitlines()
        self.assertEqual(json.loads(lines[-2]), {"type": "custom-title", "customTitle": "新的 标题", "sessionId": fx.SID_A})
        self.assertEqual(json.loads(lines[-1]), {"type": "tag", "tag": "lpu", "sessionId": fx.SID_A})
        a = self.sessions()[fx.SID_A]
        self.assertEqual((a["title"], a["tag"]), ("新的 标题", "lpu"))
        self.store.set_tag(fx.PROJECT, fx.SID_A, "")
        self.assertIsNone(self.sessions()[fx.SID_A]["tag"])
        with self.assertRaises(StoreError):
            self.store.rename(fx.PROJECT, fx.SID_A, "   ")

    def test_append_adds_missing_newline(self):
        path = self.root / "projects" / fx.PROJECT / (fx.SID_B + ".jsonl")
        path.write_bytes(path.read_bytes().rstrip(b"\n"))
        self.store.rename(fx.PROJECT, fx.SID_B, "x")
        for line in path.read_bytes().splitlines():
            json.loads(line)

    def test_delete_to_trash_and_restore(self):
        pdir = self.root / "projects" / fx.PROJECT
        res = self.store.delete_sessions([{"project": fx.PROJECT, "id": fx.SID_A}])
        self.assertTrue(res[0]["ok"], res)
        for p in (pdir / (fx.SID_A + ".jsonl"), pdir / fx.SID_A, self.root / "file-history" / fx.SID_A,
                  self.root / "session-env" / fx.SID_A):
            self.assertFalse(p.exists(), p)
        self.assertNotIn(fx.SID_A, self.sessions())
        trash = self.store.list_trash()
        self.assertEqual(len(trash), 1)
        self.assertEqual(trash[0]["label"], "Softmax 瓶颈分析")
        self.assertEqual(len(trash[0]["items"]), 4)
        self.assertEqual(self.store.restore(trash[0]["id"]), [])
        self.assertTrue((pdir / fx.SID_A / "subagents" / "agent-abc123.jsonl").exists())
        self.assertTrue((self.root / "file-history" / fx.SID_A / "f@v1").exists())
        self.assertIn(fx.SID_A, self.sessions())
        self.assertEqual(self.store.list_trash(), [])

    def test_restore_conflict_keeps_entry(self):
        self.store.delete_sessions([{"project": fx.PROJECT, "id": fx.SID_B}])
        path = self.root / "projects" / fx.PROJECT / (fx.SID_B + ".jsonl")
        path.write_text("{}\n")
        entry = self.store.list_trash()[0]
        problems = self.store.restore(entry["id"])
        self.assertEqual(len(problems), 1)
        self.assertEqual(len(self.store.list_trash()), 1)
        self.store.purge(entry["id"])
        self.assertEqual(self.store.list_trash(), [])

    def test_running_session_cannot_be_deleted(self):
        res = self.store.delete_sessions([{"project": fx.PROJECT, "id": fx.SID_RUN}])
        self.assertFalse(res[0]["ok"])
        self.assertIn("运行", res[0]["error"])
        self.assertTrue((self.root / "projects" / fx.PROJECT / (fx.SID_RUN + ".jsonl")).exists())

    def test_locked_file_during_delete(self):
        """Simulate Windows refusing to move a file held open by another process."""
        from unittest import mock
        real_move = shutil.move
        pdir = self.root / "projects" / fx.PROJECT

        def fail_on(name):
            def fake(src, dst):
                if Path(src).name == name:
                    raise PermissionError(13, "file is locked", src)
                return real_move(src, dst)
            return fake

        # First item locked: nothing moved, no empty trash entry left behind.
        with mock.patch("claude_manager.store.shutil.move", side_effect=fail_on(fx.SID_A + ".jsonl")):
            res = self.store.delete_sessions([{"project": fx.PROJECT, "id": fx.SID_A}])
        self.assertFalse(res[0]["ok"])
        self.assertTrue((pdir / (fx.SID_A + ".jsonl")).exists())
        self.assertEqual(self.store.list_trash(), [])
        # Later item locked: what was moved is recorded and can be restored.
        with mock.patch("claude_manager.store.shutil.move", side_effect=fail_on(fx.SID_A)):
            res = self.store.delete_sessions([{"project": fx.PROJECT, "id": fx.SID_A}])
        self.assertFalse(res[0]["ok"])
        trash = self.store.list_trash()
        self.assertEqual([Path(i["orig"]).name for i in trash[0]["items"]], [fx.SID_A + ".jsonl"])
        self.assertEqual(self.store.restore(trash[0]["id"]), [])
        self.assertTrue((pdir / (fx.SID_A + ".jsonl")).exists())

    def test_permanent_delete(self):
        res = self.store.delete_sessions([{"project": fx.PROJECT, "id": fx.SID_A}], permanent=True)
        self.assertTrue(res[0]["ok"])
        self.assertEqual(self.store.list_trash(), [])
        self.assertFalse((self.root / "file-history" / fx.SID_A).exists())

    def test_path_traversal_rejected(self):
        for project, sid in (("..", fx.SID_A), (fx.PROJECT, "../../settings"), ("a/b", fx.SID_A),
                             (fx.PROJECT, "..\\x"), ("", fx.SID_A), (fx.PROJECT, None)):
            with self.assertRaises(StoreError):
                self.store.session_path(project, sid)
        with self.assertRaises(StoreError):
            self.store.session_path(fx.PROJECT, fx.SID_A, "../../x")
        with self.assertRaises(StoreError):
            self.store.read_file("../outside.txt")
        with self.assertRaises(StoreError):
            self.store.restore("../../etc")

    def test_orphans(self):
        orphans = self.store.find_orphans()
        rels = sorted(o["rel"] for o in orphans)
        self.assertEqual(rels, ["file-history/" + fx.ORPHAN, "session-env/" + fx.ORPHAN])
        self.assertEqual(self.store.clean_orphans(), 2)
        self.assertEqual(self.store.find_orphans(), [])
        self.assertEqual(self.store.list_trash()[0]["kind"], "orphans")

    def test_search(self):
        res = self.store.search("softmax")["results"]
        self.assertEqual([r["id"] for r in res], [fx.SID_A])
        self.assertTrue(res[0]["meta_hit"])
        roles = {h["role"] for h in res[0]["hits"]}
        self.assertEqual(roles, {"user", "assistant"})  # thinking / tools only with deep=True
        deep = self.store.search("softmax", deep=True)["results"][0]
        self.assertIn("thinking", {h["role"] for h in deep["hits"]})
        self.assertGreater(deep["count"], res[0]["count"])
        self.assertEqual(self.store.search("")["results"], [])
        self.assertNotIn("blob", json.dumps(self.store.search("huge blob")))

    def test_files(self):
        paths = [f["path"] for f in self.store.list_files()]
        self.assertIn("CLAUDE.md", paths)
        mem = "projects/%s/memory/MEMORY.md" % fx.PROJECT
        self.assertIn(mem, paths)
        self.store.write_file(mem, "# 新内容\n")
        self.assertEqual(self.store.read_file(mem)["content"], "# 新内容\n")
        with self.assertRaises(StoreError):
            self.store.write_file("settings.json", "{bad json")
        self.assertEqual(json.loads((self.root / "settings.json").read_text()), {"model": "opus"})
        with self.assertRaises(StoreError):
            self.store.delete_file("settings.json")
        self.store.delete_file(mem)
        self.assertFalse((self.root / mem).exists())
        self.assertEqual(self.store.list_trash()[0]["kind"], "file")

    def test_markdown_export(self):
        detail = self.store.session_detail(fx.PROJECT, fx.SID_A)
        md = parsing.to_markdown("T", [("ID", fx.SID_A)], detail["messages"])
        self.assertIn("## 用户", md)
        self.assertIn("结论：**Softmax**", md)
        self.assertIn("🔧 **Bash** `List files`", md)
        self.assertNotIn("Think about softmax", md)
        self.assertNotIn("Caveat", md)

    def test_path_helpers(self):
        self.assertEqual(sanitize_path("/home/zhangyk/workspace"), "-home-zhangyk-workspace")
        self.assertEqual(sanitize_path("C:\\Users\\me\\proj"), "C--Users-me-proj")
        self.assertEqual(guess_project_path("C--Users-me-proj"), "C:\\Users\\me\\proj")
        self.assertEqual(guess_project_path("-home-me-proj"), "/home/me/proj")

    def test_missing_claude_dir(self):
        store = Store(self.tmp / "nope", self.tmp / "data2")
        self.assertEqual(store.list_projects(), [])
        self.assertEqual(store.list_sessions(), [])
        self.assertEqual(store.find_orphans(), [])
        self.assertEqual(store.storage_report()["usage"], [])


if __name__ == "__main__":
    unittest.main()
