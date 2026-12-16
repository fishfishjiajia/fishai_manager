"""File-system level operations on a Claude Code config directory (``~/.claude``)."""
from __future__ import annotations

import collections
import json
import os
import re
import shutil
import stat
import sys
import threading
import time
import uuid as uuidlib
from pathlib import Path

from . import parsing

_SID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_AGENT_RE = re.compile(r"^agent-[A-Za-z0-9_-]{1,120}$")
_TRASH_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
# Never treat these entries of a project directory as session data.
_PROJECT_RESERVED = {"memory"}
# Per-session data that lives outside projects/<project>/ (dirs named after the session id).
_SESSION_DIRS = ("file-history", "session-env", "tasks")


class StoreError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def default_claude_dir():
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def default_data_dir():
    new_dir = Path.home() / ".fishai-manager"
    legacy_dir = Path.home() / ".claude-manager"
    if not new_dir.exists() and legacy_dir.exists():
        return legacy_dir
    return new_dir


def sanitize_path(path):
    """Reproduce Claude Code's project directory naming (``/a/b_c`` -> ``-a-b-c``)."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def guess_project_path(name):
    """Best-effort (lossy) inverse of :func:`sanitize_path`, used when no cwd is known."""
    m = re.match(r"^([A-Za-z])--(.*)$", name)
    if m:
        return m.group(1) + ":\\" + m.group(2).replace("-", "\\")
    return name.replace("-", "/")


def path_size(p):
    try:
        st = p.lstat()
    except OSError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def _rm_readonly(func, path, _exc):
    # Windows refuses to delete read-only files; clear the flag and retry.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_path(p):
    if p.is_dir() and not p.is_symlink():
        if sys.version_info >= (3, 12):
            shutil.rmtree(p, onexc=_rm_readonly)
        else:
            shutil.rmtree(p, onerror=_rm_readonly)
    elif p.exists() or p.is_symlink():
        try:
            p.unlink()
        except PermissionError:
            os.chmod(p, stat.S_IWRITE)
            p.unlink()


_kernel32 = None


def _pid_alive_windows(pid):
    global _kernel32
    import ctypes
    from ctypes import wintypes
    if _kernel32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        _kernel32 = k
    handle = _kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        # Access denied means the process exists but belongs to someone else.
        return ctypes.get_last_error() == 5
    try:
        code = wintypes.DWORD()
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(handle)


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _iso_from_mtime(mtime):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(mtime)) + "Z"


def _within(base, target):
    try:
        base = os.path.realpath(str(base))
        target = os.path.realpath(str(target))
        return os.path.commonpath([base, target]) == base
    except ValueError:  # different drives on Windows
        return False


def load_json_object(path):
    """Read a JSON object from *path*, returning ``(dict_or_none, exists, error_msg)``."""
    if not path.is_file():
        return {}, False, None
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        return None, True, "读取失败: %s" % exc
    if not text.strip():
        return {}, True, None
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, True, "JSON 格式错误: %s" % exc
    if not isinstance(data, dict):
        return None, True, "配置文件根节点必须是 JSON 对象"
    return data, True, None


def write_json_object(path, data):
    """Atomically write *data* as formatted UTF-8 JSON to *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(path.name + ".cm-tmp")
    tmp.write_bytes(content.encode("utf-8"))
    os.replace(str(tmp), str(path))


class Store:
    source = "claude"
    source_label = "Claude Code"
    assistant_name = "Claude"
    cli_name = "claude"

    def __init__(self, claude_dir=None, data_dir=None, claude_json=None):
        self.root = Path(claude_dir or default_claude_dir()).expanduser().resolve()
        self.data_dir = Path(data_dir or default_data_dir()).expanduser().resolve()
        self.trash_dir = self.data_dir / "trash"
        self._claude_json = Path(claude_json).expanduser().resolve() if claude_json is not None else None
        self._lock = threading.RLock()
        self._summary_cache = {}
        self._transcript_cache = collections.OrderedDict()

    @property
    def mcp_config_path(self):
        if self._claude_json is not None:
            return self._claude_json
        inside = self.root / ".claude.json"
        if inside.is_file():
            return inside
        if self.root.name == ".claude":
            return self.root.parent / ".claude.json"
        return inside

    @property
    def projects_dir(self):
        return self.root / "projects"

    @property
    def skills_dir(self):
        return self.root / "skills"

    # ------------------------------------------------------------------ validation

    def project_dir(self, name):
        if not isinstance(name, str) or not name or name in (".", "..") \
                or "/" in name or "\\" in name or "\x00" in name:
            raise StoreError("非法的项目名")
        p = self.projects_dir / name
        if not p.is_dir():
            raise StoreError("项目不存在: %s" % name, 404)
        return p

    def session_path(self, project, sid, agent=None):
        if not isinstance(sid, str) or not _SID_RE.match(sid) or ".." in sid:
            raise StoreError("非法的会话 ID")
        pdir = self.project_dir(project)
        if agent:
            if not _AGENT_RE.match(agent):
                raise StoreError("非法的子代理 ID")
            p = pdir / sid / "subagents" / (agent + ".jsonl")
        else:
            p = pdir / (sid + ".jsonl")
        if not p.is_file():
            raise StoreError("会话不存在", 404)
        return p

    # ------------------------------------------------------------------ listing

    def running_sessions(self):
        """Sessions of live Claude Code processes, from ``sessions/<pid>.json``."""
        result = {}
        sdir = self.root / "sessions"
        if not sdir.is_dir():
            return result
        for f in sdir.glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            sid = data.get("sessionId")
            if sid and pid_alive(data.get("pid")):
                result[sid] = {"pid": data.get("pid"), "status": data.get("status"),
                               "name": data.get("name"), "cwd": data.get("cwd")}
        return result

    def _summary(self, path):
        st = path.stat()
        key = str(path)
        with self._lock:
            hit = self._summary_cache.get(key)
            if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
                return hit[2], st
        info = parsing.summarize(path)
        with self._lock:
            self._summary_cache[key] = (st.st_size, st.st_mtime_ns, info)
        return info, st

    def _session_files(self, pdir):
        for f in pdir.glob("*.jsonl"):
            if f.name.startswith("agent-") or not f.is_file():
                continue
            yield f

    def _session_entry(self, project, f, running):
        info, st = self._summary(f)
        sid = f.stem
        sub_dir = f.with_suffix("") / "subagents"
        subagents = len(list(sub_dir.glob("agent-*.jsonl"))) if sub_dir.is_dir() else 0
        entry = dict(info)
        entry.update({
            "id": sid, "project": project, "size": st.st_size,
            "mtime": _iso_from_mtime(st.st_mtime),
            "title": parsing.display_title(info),
            "running": running.get(sid), "subagents": subagents,
        })
        entry["resume"] = self.resume_commands(info.get("cwd") or guess_project_path(project), sid)
        entry["updated"] = entry["updated"] or entry["mtime"]
        entry["created"] = entry["created"] or entry["mtime"]
        return entry

    def list_sessions(self, project=None):
        running = self.running_sessions()
        if project:
            dirs = [(project, self.project_dir(project))]
        else:
            dirs = [(d.name, d) for d in self._project_dirs()]
        out = []
        for name, pdir in dirs:
            for f in self._session_files(pdir):
                try:
                    out.append(self._session_entry(name, f, running))
                except OSError:
                    continue
        out.sort(key=lambda e: e["updated"] or "", reverse=True)
        return out

    def _project_dirs(self):
        if not self.projects_dir.is_dir():
            return []
        return sorted(d for d in self.projects_dir.iterdir() if d.is_dir())

    def list_projects(self):
        running = self.running_sessions()
        projects = []
        for pdir in self._project_dirs():
            cwds = collections.Counter()
            count = size = live = 0
            updated = None
            for f in self._session_files(pdir):
                try:
                    info, st = self._summary(f)
                except OSError:
                    continue
                count += 1
                live += f.stem in running
                size += st.st_size
                u = info["updated"] or _iso_from_mtime(st.st_mtime)
                updated = max(updated or u, u)
                if info["cwd"]:
                    cwds[info["cwd"]] += 1
            exact = [c for c in cwds if sanitize_path(c) == pdir.name]
            if exact:
                path = exact[0]
            elif cwds:
                path = cwds.most_common(1)[0][0]
            else:
                path = guess_project_path(pdir.name)
            mem = pdir / "memory"
            projects.append({
                "name": pdir.name, "path": path, "sessions": count, "size": size,
                "updated": updated,
                "memory_files": len(list(mem.glob("*.md"))) if mem.is_dir() else 0,
                "running": live,
            })
        projects.sort(key=lambda p: p["updated"] or "", reverse=True)
        return projects

    # ------------------------------------------------------------------ detail

    def subagents(self, project, sid):
        sub_dir = self.project_dir(project) / sid / "subagents"
        result = []
        if not sub_dir.is_dir():
            return result
        for f in sorted(sub_dir.glob("agent-*.jsonl"), key=lambda p: p.stat().st_mtime):
            meta = {}
            meta_file = f.with_name(f.stem + ".meta.json")
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    meta = {}
            result.append({"id": f.stem, "size": f.stat().st_size,
                           "description": meta.get("description"),
                           "agent_type": meta.get("agentType"),
                           "tool_use_id": meta.get("toolUseId")})
        return result

    def transcript(self, project, sid, agent=None):
        path = self.session_path(project, sid, agent)
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        with self._lock:
            if key in self._transcript_cache:
                self._transcript_cache.move_to_end(key)
                return self._transcript_cache[key]
        messages = parsing.load_transcript(path)
        with self._lock:
            self._transcript_cache[key] = messages
            while len(self._transcript_cache) > 4:
                self._transcript_cache.popitem(last=False)
        return messages

    def session_detail(self, project, sid, agent=None):
        running = self.running_sessions()
        main_path = self.session_path(project, sid)
        entry = self._session_entry(project, main_path, running)
        entry["subagent_list"] = self.subagents(project, sid)
        entry["related"] = [{"path": str(p), "size": path_size(p)}
                            for p in self.related_paths(project, sid)]
        return {"session": entry, "agent": agent,
                "messages": self.transcript(project, sid, agent)}

    def record(self, project, sid, uuid, agent=None):
        if not isinstance(uuid, str) or not re.match(r"^[A-Za-z0-9-]{8,64}$", uuid):
            raise StoreError("非法的记录 ID")
        rec = parsing.find_record(self.session_path(project, sid, agent), uuid)
        if rec is None:
            raise StoreError("记录不存在", 404)
        return rec

    @staticmethod
    def resume_commands(cwd, sid):
        if os.name == "nt":
            ps = "Set-Location -LiteralPath '%s'; claude --resume %s" % (cwd.replace("'", "''"), sid)
            cmd = 'cd /d "%s" && claude --resume %s' % (cwd, sid)
            return [{"label": "PowerShell", "command": ps}, {"label": "CMD", "command": cmd}]
        quoted = "'" + cwd.replace("'", "'\\''") + "'"
        return [{"label": "Shell", "command": "cd %s && claude --resume %s" % (quoted, sid)}]

    # ------------------------------------------------------------------ search

    def search(self, query, project=None, deep=False, max_sessions=100, per_session=5):
        needle = (query or "").strip().lower()
        if not needle:
            return {"results": [], "truncated": False}
        results = []
        truncated = False
        for s in self.list_sessions(project):
            path = self.projects_dir / s["project"] / (s["id"] + ".jsonl")
            hits, count = [], 0
            try:
                for rec in parsing.iter_records(path):
                    for role, text in parsing.searchable_texts(rec, deep):
                        low = text.lower()
                        pos = low.find(needle)
                        if pos < 0:
                            continue
                        count += low.count(needle)
                        if len(hits) < per_session:
                            hits.append({"uuid": rec.get("uuid"), "role": role,
                                         "ts": rec.get("timestamp"),
                                         "sidechain": bool(rec.get("isSidechain")),
                                         "snippet": parsing.snippet(text, pos, len(needle))})
            except OSError:
                continue
            meta_hit = needle in (s["title"] or "").lower() or needle in (s.get("tag") or "").lower() \
                or needle == s["id"].lower()
            if hits or meta_hit:
                if len(results) >= max_sessions:
                    truncated = True
                    break
                results.append({"id": s["id"], "project": s["project"], "title": s["title"],
                                "tag": s.get("tag"), "updated": s["updated"], "cwd": s.get("cwd"),
                                "count": count, "hits": hits, "meta_hit": meta_hit})
        results.sort(key=lambda r: (r["meta_hit"], r["count"]), reverse=True)
        return {"results": results, "truncated": truncated}

    # ------------------------------------------------------------------ rename / tag

    def _append_record(self, path, record):
        data = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        with open(path, "rb+") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() > 0:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    data = b"\n" + data
            fh.seek(0, os.SEEK_END)
            fh.write(data)

    def rename(self, project, sid, title):
        title = " ".join(str(title or "").split())
        if not title:
            raise StoreError("标题不能为空")
        if len(title) > 200:
            raise StoreError("标题过长 (最多 200 字)")
        self._append_record(self.session_path(project, sid),
                            {"type": "custom-title", "customTitle": title, "sessionId": sid})

    def set_tag(self, project, sid, tag):
        tag = " ".join(str(tag or "").split())
        if len(tag) > 60:
            raise StoreError("标签过长 (最多 60 字)")
        self._append_record(self.session_path(project, sid),
                            {"type": "tag", "tag": tag, "sessionId": sid})

    # ------------------------------------------------------------------ delete / trash

    def related_paths(self, project, sid):
        """Every file/dir belonging to a session (transcript, subagents, file history...)."""
        pdir = self.project_dir(project)
        paths = [pdir / (sid + ".jsonl"), pdir / sid]
        # Shared per-session data is only removed if no other project holds this session.
        elsewhere = any((d / (sid + ".jsonl")).exists()
                        for d in self._project_dirs() if d.name != pdir.name)
        if not elsewhere:
            paths += [self.root / base / sid for base in _SESSION_DIRS]
            paths.append(self.root / "debug" / (sid + ".txt"))
            todos = self.root / "todos"
            if todos.is_dir():
                paths += sorted(todos.glob(sid + "-*.json"))
        return [p for p in paths if p.exists() or p.is_symlink()]

    def _to_trash(self, kind, label, info, paths):
        entry_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuidlib.uuid4().hex[:6]
        edir = self.trash_dir / entry_id
        (edir / "items").mkdir(parents=True)
        items = []
        try:
            for i, p in enumerate(paths):
                stored = "%d_%s" % (i, p.name)
                size = path_size(p)
                shutil.move(str(p), str(edir / "items" / stored))
                items.append({"orig": str(p), "stored": stored, "size": size})
        finally:
            # Always record what was moved, even if a later move failed (e.g. a file
            # locked by a running process on Windows), so it can still be restored.
            if items:
                manifest = {"id": entry_id, "kind": kind, "label": label, "info": info,
                            "deleted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "claude_dir": str(self.root), "items": items}
                (edir / "manifest.json").write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                remove_path(edir)
        return entry_id

    def delete_sessions(self, items, permanent=False):
        running = self.running_sessions()
        results = []
        for item in items:
            project, sid = item.get("project"), item.get("id")
            try:
                path = self.session_path(project, sid)
                if sid in running:
                    raise StoreError("会话正在运行 (pid %s)，请先退出该 Claude 进程"
                                     % running[sid]["pid"])
                info, _ = self._summary(path)
                title = parsing.display_title(info) or sid
                paths = self.related_paths(project, sid)
                with self._lock:
                    if permanent:
                        for p in paths:
                            remove_path(p)
                    else:
                        self._to_trash("session", title,
                                       {"project": project, "session_id": sid,
                                        "cwd": info.get("cwd")}, paths)
                    self._summary_cache.pop(str(path), None)
                results.append({"project": project, "id": sid, "ok": True})
            except (StoreError, OSError) as exc:
                results.append({"project": project, "id": sid, "ok": False, "error": str(exc)})
        return results

    def delete_project(self, project, permanent=False):
        pdir = self.project_dir(project)
        running = self.running_sessions()
        sfiles = list(self._session_files(pdir))
        live = [(f.stem, running[f.stem]) for f in sfiles if f.stem in running]
        if live:
            pids = ", ".join(str(info.get("pid")) for _, info in live if info.get("pid"))
            raise StoreError("项目中有正在运行的会话%s，请先退出相关 Claude 进程"
                             % ((" (pid %s)" % pids) if pids else ""))

        cwds = collections.Counter()
        for f in sfiles:
            try:
                info, _ = self._summary(f)
                if info.get("cwd"):
                    cwds[info["cwd"]] += 1
            except OSError:
                continue
        exact = [c for c in cwds if sanitize_path(c) == pdir.name]
        proj_path = exact[0] if exact else (cwds.most_common(1)[0][0] if cwds else guess_project_path(pdir.name))

        other_dirs = [d for d in self._project_dirs() if d.name != pdir.name]
        paths = []
        seen = set()
        for f in sfiles:
            sid = f.stem
            elsewhere = any((d / (sid + ".jsonl")).exists() for d in other_dirs)
            if not elsewhere:
                extra = [self.root / base / sid for base in _SESSION_DIRS]
                extra.append(self.root / "debug" / (sid + ".txt"))
                todos = self.root / "todos"
                if todos.is_dir():
                    extra += sorted(todos.glob(sid + "-*.json"))
                for p in extra:
                    key = str(p)
                    if key not in seen and (p.exists() or p.is_symlink()):
                        seen.add(key)
                        paths.append(p)
        paths.append(pdir)

        total_size = sum(path_size(p) for p in paths)
        mem_dir = pdir / "memory"
        mem_count = len(list(mem_dir.glob("*.md"))) if mem_dir.is_dir() else 0
        with self._lock:
            if permanent:
                for p in paths:
                    remove_path(p)
            else:
                self._to_trash(
                    "project", proj_path,
                    {"project": project, "path": proj_path,
                     "sessions": len(sfiles), "memory_files": mem_count},
                    paths,
                )
            self._summary_cache.clear()
            self._transcript_cache.clear()
        return {"project": project, "path": proj_path, "sessions": len(sfiles),
                "memory_files": mem_count, "size": total_size}

    def list_trash(self):
        entries = []
        if not self.trash_dir.is_dir():
            return entries
        for edir in sorted(self.trash_dir.iterdir(), reverse=True):
            mf = edir / "manifest.json"
            if not mf.is_file():
                continue
            try:
                m = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            m["size"] = sum(i.get("size", 0) for i in m.get("items", []))
            m["foreign"] = os.path.normcase(m.get("claude_dir", "")) != os.path.normcase(str(self.root))
            entries.append(m)
        return entries

    def _trash_entry(self, entry_id):
        if not isinstance(entry_id, str) or not _TRASH_RE.match(entry_id):
            raise StoreError("非法的回收站条目")
        edir = self.trash_dir / entry_id
        if not (edir / "manifest.json").is_file():
            raise StoreError("回收站条目不存在", 404)
        return edir

    def restore(self, entry_id):
        edir = self._trash_entry(entry_id)
        manifest = json.loads((edir / "manifest.json").read_text(encoding="utf-8"))
        problems = []
        remaining = []
        with self._lock:
            for item in manifest.get("items", []):
                orig = Path(item["orig"])
                src = edir / "items" / item["stored"]
                if not src.exists() and not src.is_symlink():
                    continue  # already restored by an earlier, partially failed attempt
                if not _within(self.root, orig):
                    problems.append("%s 不在当前 .claude 目录内" % orig)
                    remaining.append(item)
                    continue
                if orig.exists():
                    problems.append("目标已存在: %s" % orig)
                    remaining.append(item)
                    continue
                orig.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(orig))
            if remaining:
                manifest["items"] = remaining
                (edir / "manifest.json").write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                remove_path(edir)
            self._summary_cache.clear()
        return problems

    def purge(self, entry_id):
        edir = self._trash_entry(entry_id)
        remove_path(edir)

    # ------------------------------------------------------------------ storage / orphans

    def storage_report(self):
        usage = []
        if self.root.is_dir():
            for p in sorted(self.root.iterdir()):
                usage.append({"name": p.name, "dir": p.is_dir(), "size": path_size(p)})
        usage.sort(key=lambda u: u["size"], reverse=True)
        settings = {}
        try:
            settings = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        orphans = self.find_orphans()
        trash = self.list_trash()
        return {
            "usage": usage, "total": sum(u["size"] for u in usage),
            "cleanup_period_days": settings.get("cleanupPeriodDays") if isinstance(settings, dict) else None,
            "orphans": orphans, "orphan_size": sum(o["size"] for o in orphans),
            "trash_size": sum(t["size"] for t in trash), "trash_count": len(trash),
            "trash_dir": str(self.trash_dir),
        }

    def find_orphans(self, min_age_seconds=3600):
        """Per-session data whose transcript no longer exists anywhere."""
        known = set()
        for pdir in self._project_dirs():
            known.update(f.stem for f in pdir.glob("*.jsonl"))
        known.update(self.running_sessions())
        now = time.time()
        found = []

        def consider(p, reason):
            try:
                if now - p.stat().st_mtime < min_age_seconds:
                    return
            except OSError:
                return
            found.append({"path": str(p), "rel": p.relative_to(self.root).as_posix(),
                          "reason": reason, "size": path_size(p)})

        for base in _SESSION_DIRS:
            bdir = self.root / base
            if bdir.is_dir():
                for d in bdir.iterdir():
                    if d.name not in known:
                        consider(d, base)
        for pdir in self._project_dirs():
            for d in pdir.iterdir():
                if d.is_dir() and d.name not in _PROJECT_RESERVED and d.name not in known \
                        and _SID_RE.match(d.name):
                    consider(d, "subagents/tool-results")
        todos = self.root / "todos"
        if todos.is_dir():
            for f in todos.glob("*.json"):
                if f.name.split("-agent-")[0] not in known:
                    consider(f, "todos")
        found.sort(key=lambda o: o["size"], reverse=True)
        return found

    def clean_orphans(self, rels=None):
        orphans = {o["rel"]: o for o in self.find_orphans()}
        chosen = [orphans[r] for r in rels if r in orphans] if rels else list(orphans.values())
        if not chosen:
            return 0
        with self._lock:
            self._to_trash("orphans", "孤立数据 %d 项" % len(chosen), {},
                           [Path(o["path"]) for o in chosen])
        return len(chosen)

    # ------------------------------------------------------------------ config / memory files

    def list_files(self):
        files = []

        def add(p, group, deletable=True, creatable=False):
            name = (p.parent.name + "/SKILL.md") if p.name == "SKILL.md" else p.name
            if p.is_file():
                st = p.stat()
                files.append({"path": p.relative_to(self.root).as_posix(), "group": group,
                              "name": name, "size": st.st_size,
                              "mtime": _iso_from_mtime(st.st_mtime), "deletable": deletable,
                              "exists": True})
            elif creatable:
                files.append({"path": p.relative_to(self.root).as_posix(), "group": group,
                              "name": name, "size": 0, "mtime": None,
                              "deletable": False, "exists": False})

        add(self.root / "CLAUDE.md", "全局配置", deletable=False, creatable=True)
        add(self.root / "settings.json", "全局配置", deletable=False, creatable=True)
        for name in ("settings.local.json", "keybindings.json"):
            add(self.root / name, "全局配置", deletable=False)
        for sub, group in (("agents", "Agents"), ("commands", "Commands"),
                           ("output-styles", "Output Styles")):
            d = self.root / sub
            if d.is_dir():
                for p in sorted(d.rglob("*.md")):
                    add(p, group)
        skills = self.root / "skills"
        if skills.is_dir():
            for p in sorted(skills.glob("*/SKILL.md")):
                add(p, "Skills")
        projects = {p["name"]: p["path"] for p in self.list_projects()}
        for pdir in self._project_dirs():
            mem = pdir / "memory"
            if mem.is_dir():
                for p in sorted(mem.glob("*.md")):
                    add(p, "记忆 · " + projects.get(pdir.name, pdir.name))
        return files

    def _allowed_file(self, rel):
        if not isinstance(rel, str):
            raise StoreError("非法路径")
        for f in self.list_files():
            if f["path"] == rel:
                return self.root / rel, f
        raise StoreError("不允许访问该文件", 403)

    def read_file(self, rel):
        path, meta = self._allowed_file(rel)
        meta = dict(meta)
        meta["content"] = path.read_bytes().decode("utf-8", "replace") if path.is_file() else ""
        return meta

    def write_file(self, rel, content):
        path, _ = self._allowed_file(rel)
        if not isinstance(content, str):
            raise StoreError("内容必须是文本")
        if path.suffix == ".json" and content.strip():
            try:
                json.loads(content)
            except ValueError as exc:
                raise StoreError("JSON 格式错误: %s" % exc)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".cm-tmp")
        tmp.write_bytes(content.encode("utf-8"))
        os.replace(str(tmp), str(path))

    def delete_file(self, rel):
        path, meta = self._allowed_file(rel)
        if not meta["deletable"]:
            raise StoreError("该文件不可删除")
        with self._lock:
            self._to_trash("file", rel, {}, [path])

    # ------------------------------------------------------------------ quick settings

    def get_settings(self):
        path = self.root / "settings.json"
        data, exists, err = load_json_object(path)
        cfg = data if isinstance(data, dict) else {}

        perms = cfg.get("permissions")
        mode = perms.get("defaultMode") if isinstance(perms, dict) else None
        bypass_explicit = isinstance(mode, str) and bool(mode)
        bypass_enabled = mode == "bypassPermissions"

        auto_mem = cfg.get("autoMemoryEnabled")
        auto_mem_explicit = isinstance(auto_mem, bool)
        auto_mem_enabled = auto_mem if auto_mem_explicit else True

        return {
            "settings_path": "settings.json",
            "exists": exists,
            "error": err,
            "options": [
                {
                    "key": "bypass_permissions",
                    "label": "Bypass 权限模式",
                    "description": "在 settings.json 中设置 permissions.defaultMode = \"bypassPermissions\"，跳过工具与命令执行权限确认（仅建议在受信任或隔离环境开启）",
                    "supported": True,
                    "danger": True,
                    "config_key": "permissions.defaultMode",
                    "enabled": bypass_enabled,
                    "explicit": bypass_explicit,
                    "current_value": mode if bypass_explicit else "default",
                },
                {
                    "key": "auto_memory",
                    "label": "自动记忆",
                    "description": "在 settings.json 中设置 autoMemoryEnabled，控制是否自动记录和更新项目记忆（memory）；未配置时默认开启",
                    "supported": True,
                    "danger": False,
                    "config_key": "autoMemoryEnabled",
                    "enabled": auto_mem_enabled,
                    "explicit": auto_mem_explicit,
                    "current_value": auto_mem_enabled,
                },
            ],
        }

    def update_setting(self, key, enabled):
        if not isinstance(enabled, bool):
            raise StoreError("enabled 必须是布尔值")
        if key not in ("bypass_permissions", "auto_memory"):
            raise StoreError("未知的配置项: %s" % key)
        path = self.root / "settings.json"
        with self._lock:
            data, _exists, err = load_json_object(path)
            if err:
                raise StoreError("无法修改 settings.json：%s" % err)
            if key == "bypass_permissions":
                if enabled:
                    perms = data.get("permissions")
                    if perms is None:
                        perms = {}
                        data["permissions"] = perms
                    elif not isinstance(perms, dict):
                        raise StoreError("settings.json 中的 permissions 字段不是对象")
                    perms["defaultMode"] = "bypassPermissions"
                else:
                    perms = data.get("permissions")
                    if isinstance(perms, dict) and perms.get("defaultMode") == "bypassPermissions":
                        perms.pop("defaultMode", None)
                        if not perms:
                            data.pop("permissions", None)
            elif key == "auto_memory":
                data["autoMemoryEnabled"] = enabled
            write_json_object(path, data)
        return self.get_settings()
