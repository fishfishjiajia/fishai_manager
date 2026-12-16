"""File-system level operations on an Antigravity CLI data directory (``~/.gemini/antigravity-cli``)."""
from __future__ import annotations

import collections
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid as uuidlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import agy_parsing, parsing
from .store import (
    StoreError,
    _SID_RE,
    _TRASH_RE,
    _iso_from_mtime,
    _within,
    default_data_dir,
    load_json_object,
    path_size,
    remove_path,
    sanitize_path,
    write_json_object,
)

_DEFAULT_PROJECT = "_default"
_DEFAULT_PROJECT_LABEL = "(无工作区)"
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|\+00:00)?$")


def default_agy_dir():
    env = os.environ.get("AGY_DATA_DIR")
    return Path(env).expanduser() if env else Path.home() / ".gemini" / "antigravity-cli"


def uri_to_path(uri):
    """Convert a ``file:///...`` workspace URI into a local file-system path."""
    if not isinstance(uri, str) or not uri.strip():
        return None
    uri = uri.strip()
    if not uri.lower().startswith("file://"):
        return uri
    parsed = urlsplit(uri)
    raw = unquote(parsed.path or "")
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return "//" + parsed.netloc + raw
    m = re.match(r"^/([A-Za-z]:)(/.*)?$", raw)
    if m:
        drive, rest = m.group(1), (m.group(2) or "/").replace("/", "\\")
        return drive + rest
    return raw or None


def normalize_timestamp(ts):
    """Convert SQLite UTC timestamps like ``2026-12-15 10:39:30.06+00:00`` to ISO-8601."""
    if not isinstance(ts, str) or not ts.strip() or ts.startswith("0001-01-01"):
        return None
    m = _TS_RE.match(ts.strip())
    if m:
        return "%sT%sZ" % (m.group(1), m.group(2))
    return ts.strip()


def _parse_workspace_uris(raw):
    if not raw:
        return []
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    out = []
    for u in items:
        p = uri_to_path(u)
        if p:
            out.append(p)
    return out


class AgyStore:
    source = "agy"
    source_label = "Antigravity (AGY)"
    assistant_name = "AGY"
    cli_name = "agy"

    def __init__(self, agy_dir=None, data_dir=None, config_dir=None, agents_dir=...):
        custom = agy_dir is not None
        self.root = Path(agy_dir or default_agy_dir()).expanduser().resolve()
        self.config_dir = (
            Path(config_dir).expanduser().resolve()
            if config_dir is not None
            else (self.root.parent / "config")
        )
        if agents_dir is ...:
            self.agents_dir = None if custom else (Path.home() / ".agents")
        elif agents_dir is None:
            self.agents_dir = None
        else:
            self.agents_dir = Path(agents_dir).expanduser().resolve()
        self.data_dir = Path(data_dir or default_data_dir()).expanduser().resolve()
        self.trash_dir = self.data_dir / "trash-agy"
        self._lock = threading.RLock()
        self._summary_cache = {}
        self._transcript_cache = collections.OrderedDict()
        self._history_cache = None  # (size, mtime_ns, {sid: workspace})

    @property
    def brain_dir(self):
        return self.root / "brain"

    @property
    def conversations_dir(self):
        return self.root / "conversations"

    @property
    def annotations_dir(self):
        return self.root / "annotations"

    @property
    def presence_dir(self):
        return self.root / "presence"

    @property
    def summary_db_path(self):
        return self.root / "conversation_summaries.db"

    @property
    def mcp_config_path(self):
        return self.config_dir / "mcp_config.json"

    @property
    def skills_dir(self):
        return self.config_dir / "skills"

    @property
    def extra_skills_dirs(self):
        if self.agents_dir is not None:
            return [self.agents_dir / "skills"]
        return []

    # ------------------------------------------------------------------ metadata loading

    def _read_db_meta(self):
        """Read ``conversation_summaries.db`` strictly read-only.

        Returns ``(summaries_by_id, parent_by_child)``.
        """
        summaries = {}
        parents = {}
        db = self.summary_db_path
        if not db.is_file():
            return summaries, parents
        con = None
        try:
            con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2.0)
            con.row_factory = sqlite3.Row
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "conversation_summaries" in tables:
                cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)")}
                wanted = [
                    "conversation_id", "title", "preview", "step_count",
                    "last_modified_time", "workspace_uris", "status",
                    "project_id", "agent_name", "parent_conversation_id",
                    "not_fully_idle", "killed", "group_id",
                ]
                sel = [c for c in wanted if c in cols]
                if "conversation_id" in sel:
                    for row in con.execute("SELECT %s FROM conversation_summaries" % ", ".join(sel)):
                        d = dict(row)
                        sid = d.get("conversation_id")
                        if not sid:
                            continue
                        summaries[sid] = d
                        pid = d.get("parent_conversation_id")
                        if pid:
                            parents[sid] = pid
            if "conversation_parents" in tables:
                for cid, pid in con.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                    if cid and pid:
                        parents[cid] = pid
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
        return summaries, parents

    def _history_workspaces(self):
        """Fallback mapping ``conversation_id -> workspace`` from ``history.jsonl``."""
        hf = self.root / "history.jsonl"
        try:
            st = hf.stat()
        except OSError:
            return {}
        with self._lock:
            if self._history_cache and self._history_cache[0] == st.st_size \
                    and self._history_cache[1] == st.st_mtime_ns:
                return self._history_cache[2]
        mapping = {}
        try:
            with open(hf, "rb") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw.startswith(b"{"):
                        continue
                    try:
                        rec = json.loads(raw.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    sid = rec.get("conversationId")
                    ws = rec.get("workspace")
                    if isinstance(sid, str) and isinstance(ws, str) and ws and sid not in mapping:
                        mapping[sid] = ws
        except OSError:
            return {}
        with self._lock:
            self._history_cache = (st.st_size, st.st_mtime_ns, mapping)
        return mapping

    def _read_annotation(self, sid):
        p = self.annotations_dir / (sid + ".pbtxt")
        if not p.is_file():
            return {"title": None, "tags": [], "archived": False, "pinned": False, "starred": False}
        try:
            return agy_parsing.parse_pbtxt_annotations(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return {"title": None, "tags": [], "archived": False, "pinned": False, "starred": False}

    def _discover_ids(self):
        ids = set()
        if self.brain_dir.is_dir():
            for d in self.brain_dir.iterdir():
                if d.is_dir() and _SID_RE.match(d.name):
                    ids.add(d.name)
        if self.conversations_dir.is_dir():
            for f in self.conversations_dir.glob("*.db"):
                if f.is_file() and _SID_RE.match(f.stem):
                    ids.add(f.stem)
        return sorted(ids)

    def _transcript_file(self, sid, prefer_full=False):
        logs = self.brain_dir / sid / ".system_generated" / "logs"
        compact = logs / "transcript.jsonl"
        full = logs / "transcript_full.jsonl"
        if prefer_full:
            if full.is_file():
                return full
            if compact.is_file():
                return compact
        else:
            if compact.is_file():
                return compact
            if full.is_file():
                return full
        return None

    def _validate_sid(self, sid, label="会话 ID"):
        if not isinstance(sid, str) or not _SID_RE.match(sid) or ".." in sid:
            raise StoreError("非法的%s" % label)
        return sid

    def _session_exists(self, sid):
        return (self.brain_dir / sid).is_dir() or (self.conversations_dir / (sid + ".db")).is_file()

    def session_path(self, project, sid, agent=None, prefer_full=False):
        self._validate_sid(sid)
        target = self._validate_sid(agent, "子代理 ID") if agent else sid
        if not self._session_exists(target):
            raise StoreError("会话不存在", 404)
        tf = self._transcript_file(target, prefer_full=prefer_full)
        if tf is None:
            raise StoreError("该会话没有转录文件", 404)
        return tf

    # ------------------------------------------------------------------ running / summaries

    def running_sessions(self, db_meta=None):
        """Identify active AGY conversations from DB status and open WAL files."""
        if db_meta is None:
            db_meta, _ = self._read_db_meta()
        result = {}
        for sid, row in db_meta.items():
            status = row.get("status") or ""
            not_idle = bool(row.get("not_fully_idle"))
            if status == "CASCADE_RUN_STATUS_RUNNING" or not_idle:
                result[sid] = {"status": status or "RUNNING"}
        if self.conversations_dir.is_dir():
            for f in self.conversations_dir.glob("*.db-wal"):
                sid = f.name[:-len(".db-wal")]
                if _SID_RE.match(sid) and sid not in result:
                    result[sid] = {"status": "ACTIVE_WAL"}
        return result

    def _transcript_summary(self, path):
        st = path.stat()
        key = str(path)
        with self._lock:
            hit = self._summary_cache.get(key)
            if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
                return hit[2], st
        info = agy_parsing.summarize(path)
        with self._lock:
            self._summary_cache[key] = (st.st_size, st.st_mtime_ns, info)
        return info, st

    def _resolve_cwd(self, sid, db_row, hist_ws):
        if db_row:
            uris = _parse_workspace_uris(db_row.get("workspace_uris"))
            if uris:
                return uris[0]
        return hist_ws.get(sid)

    def _project_for_cwd(self, cwd):
        return sanitize_path(cwd) if cwd else _DEFAULT_PROJECT

    def _session_size_and_mtime(self, sid, tpath):
        size = 0
        mtime = 0.0
        db_file = self.conversations_dir / (sid + ".db")
        if db_file.is_file():
            try:
                st = db_file.stat()
                size += st.st_size
                mtime = max(mtime, st.st_mtime)
            except OSError:
                pass
        if tpath is not None and tpath.is_file():
            try:
                st = tpath.stat()
                if size == 0:
                    size = st.st_size
                mtime = max(mtime, st.st_mtime)
            except OSError:
                pass
        if mtime == 0.0:
            bdir = self.brain_dir / sid
            try:
                mtime = bdir.stat().st_mtime
            except OSError:
                mtime = time.time()
        return size, mtime

    def _build_entry(self, sid, db_meta, parents, hist_ws, running, children_map):
        row = db_meta.get(sid) or {}
        ann = self._read_annotation(sid)
        tpath = self._transcript_file(sid)
        if tpath is not None:
            try:
                info, _ = self._transcript_summary(tpath)
                info = dict(info)
            except OSError:
                info = self._empty_info()
        else:
            info = self._empty_info()

        cwd = self._resolve_cwd(sid, row, hist_ws)
        project = self._project_for_cwd(cwd)
        info["cwd"] = cwd

        db_title = (row.get("title") or "").strip() or None
        ann_title = ann.get("title")
        if ann_title and ann_title != db_title:
            info["custom_title"] = ann_title
            info["ai_title"] = db_title
        else:
            info["ai_title"] = ann_title or db_title

        tags = ann.get("tags") or []
        info["tag"] = ", ".join(tags) if tags else None
        info["tags"] = tags

        if not info.get("first_prompt") and row.get("preview"):
            info["first_prompt"] = str(row["preview"])[:500]

        size, mtime = self._session_size_and_mtime(sid, tpath)
        mtime_iso = _iso_from_mtime(mtime)
        db_updated = normalize_timestamp(row.get("last_modified_time"))
        updated = max((t for t in (info.get("updated"), db_updated, mtime_iso) if t), default=mtime_iso)
        created = info.get("created") or db_updated or mtime_iso

        entry = dict(info)
        entry.update({
            "id": sid,
            "project": project,
            "size": size,
            "mtime": mtime_iso,
            "title": parsing.display_title(info),
            "running": running.get(sid),
            "subagents": len(children_map.get(sid, [])),
            "updated": updated,
            "created": created,
            "archived": bool(ann.get("archived")),
            "pinned": bool(ann.get("pinned")),
            "starred": bool(ann.get("starred")),
            "has_transcript": tpath is not None,
        })
        entry["resume"] = self.resume_commands(cwd or "", sid)
        return entry

    @staticmethod
    def _empty_info():
        return {
            "custom_title": None, "ai_title": None, "summary": None, "tag": None,
            "first_prompt": None, "first_command": None, "last_prompt": None,
            "prompts": 0, "messages": 0, "tool_calls": 0, "compactions": 0,
            "created": None, "updated": None, "cwd": None, "git_branch": None,
            "version": None, "cost": None, "models": [],
            "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
        }

    def _collect_sessions(self):
        db_meta, parents = self._read_db_meta()
        hist_ws = self._history_workspaces()
        running = self.running_sessions(db_meta)
        all_ids = set(self._discover_ids())

        children_map = collections.defaultdict(list)
        child_ids = set()
        for cid, pid in parents.items():
            if cid in all_ids and pid in all_ids and cid != pid:
                children_map[pid].append(cid)
                child_ids.add(cid)

        entries = []
        for sid in sorted(all_ids):
            if sid in child_ids:
                continue
            entries.append(self._build_entry(sid, db_meta, parents, hist_ws, running, children_map))
        entries.sort(key=lambda e: e["updated"] or "", reverse=True)
        return entries, db_meta, children_map, running

    def list_sessions(self, project=None):
        entries, _, _, _ = self._collect_sessions()
        if project:
            if not isinstance(project, str) or project in (".", "..") \
                    or "/" in project or "\\" in project or "\x00" in project:
                raise StoreError("非法的项目名")
            entries = [e for e in entries if e["project"] == project]
        return entries

    def list_projects(self):
        entries, _, _, _ = self._collect_sessions()
        grouped = {}
        for e in entries:
            pname = e["project"]
            g = grouped.get(pname)
            if g is None:
                g = {
                    "name": pname,
                    "path": e.get("cwd") or _DEFAULT_PROJECT_LABEL,
                    "sessions": 0,
                    "size": 0,
                    "updated": None,
                    "memory_files": 0,
                    "running": 0,
                }
                grouped[pname] = g
            g["sessions"] += 1
            g["size"] += e["size"]
            g["running"] += 1 if e.get("running") else 0
            u = e.get("updated")
            if u and (g["updated"] is None or u > g["updated"]):
                g["updated"] = u
        projects = list(grouped.values())
        projects.sort(key=lambda p: p["updated"] or "", reverse=True)
        return projects

    # ------------------------------------------------------------------ detail / subagents / artifacts

    def subagents(self, project, sid, db_meta=None, children_map=None):
        self._validate_sid(sid)
        if db_meta is None or children_map is None:
            db_meta, parents = self._read_db_meta()
            all_ids = set(self._discover_ids())
            children_map = collections.defaultdict(list)
            for cid, pid in parents.items():
                if cid in all_ids and pid in all_ids and cid != pid:
                    children_map[pid].append(cid)
        result = []
        for cid in sorted(children_map.get(sid, [])):
            row = db_meta.get(cid) or {}
            ann = self._read_annotation(cid)
            tpath = self._transcript_file(cid)
            size, _ = self._session_size_and_mtime(cid, tpath)
            result.append({
                "id": cid,
                "size": size,
                "description": ann.get("title") or row.get("title") or row.get("preview") or cid,
                "agent_type": row.get("agent_name") or "subagent",
                "tool_use_id": None,
            })
        return result

    def artifacts(self, project, sid):
        self._validate_sid(sid)
        bdir = self.brain_dir / sid
        if not bdir.is_dir():
            return []
        found = []
        for p in sorted(bdir.iterdir()):
            if p.name.startswith("."):
                continue
            if p.is_file():
                try:
                    st = p.stat()
                except OSError:
                    continue
                found.append({"name": p.name, "size": st.st_size, "mtime": _iso_from_mtime(st.st_mtime)})
            elif p.is_dir() and p.name == "scratch":
                for sp in sorted(p.rglob("*")):
                    if sp.is_file():
                        try:
                            st = sp.stat()
                        except OSError:
                            continue
                        found.append({
                            "name": sp.relative_to(bdir).as_posix(),
                            "size": st.st_size,
                            "mtime": _iso_from_mtime(st.st_mtime),
                        })
        return found

    def read_artifact(self, project, sid, name):
        self._validate_sid(sid)
        if not isinstance(name, str) or not name:
            raise StoreError("非法的 Artifact 名称")
        allowed = {a["name"]: a for a in self.artifacts(project, sid)}
        if name not in allowed:
            raise StoreError("Artifact 不存在", 404)
        path = self.brain_dir / sid / name
        if not _within(self.brain_dir / sid, path) or not path.is_file():
            raise StoreError("Artifact 不存在", 404)
        meta = dict(allowed[name])
        raw = path.read_bytes()
        meta["content"] = raw.decode("utf-8", "replace")
        return meta, raw

    def transcript(self, project, sid, agent=None):
        self._validate_sid(sid)
        target = self._validate_sid(agent, "子代理 ID") if agent else sid
        if not self._session_exists(target):
            raise StoreError("会话不存在", 404)
        path = self._transcript_file(target)
        if path is None:
            return []
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        with self._lock:
            if key in self._transcript_cache:
                self._transcript_cache.move_to_end(key)
                return self._transcript_cache[key]
        messages = agy_parsing.load_transcript(path)
        with self._lock:
            self._transcript_cache[key] = messages
            while len(self._transcript_cache) > 4:
                self._transcript_cache.popitem(last=False)
        return messages

    def session_detail(self, project, sid, agent=None):
        self._validate_sid(sid)
        if not self._session_exists(sid):
            raise StoreError("会话不存在", 404)
        db_meta, parents = self._read_db_meta()
        hist_ws = self._history_workspaces()
        running = self.running_sessions(db_meta)
        all_ids = set(self._discover_ids())
        children_map = collections.defaultdict(list)
        for cid, pid in parents.items():
            if cid in all_ids and pid in all_ids and cid != pid:
                children_map[pid].append(cid)

        entry = self._build_entry(sid, db_meta, parents, hist_ws, running, children_map)
        entry["subagent_list"] = self.subagents(project, sid, db_meta=db_meta, children_map=children_map)
        entry["artifacts"] = self.artifacts(project, sid)
        entry["related"] = [{"path": str(p), "size": path_size(p)}
                            for p in self.related_paths(project, sid)]
        return {
            "session": entry,
            "agent": agent,
            "messages": self.transcript(project, sid, agent),
        }

    def record(self, project, sid, uuid, agent=None):
        if not isinstance(uuid, str) or not re.match(r"^step-\d+$", uuid):
            raise StoreError("非法的记录 ID")
        path = self.session_path(project, sid, agent)
        rec = agy_parsing.find_record(path, uuid)
        if rec is None:
            raise StoreError("记录不存在", 404)
        return rec

    @staticmethod
    def resume_commands(cwd, sid):
        if not cwd:
            return [{"label": "Shell", "command": "agy --resume %s" % sid}]
        if os.name == "nt":
            ps = "Set-Location -LiteralPath '%s'; agy --resume %s" % (cwd.replace("'", "''"), sid)
            cmd = 'cd /d "%s" && agy --resume %s' % (cwd, sid)
            return [{"label": "PowerShell", "command": ps}, {"label": "CMD", "command": cmd}]
        quoted = "'" + cwd.replace("'", "'\\''") + "'"
        return [{"label": "Shell", "command": "cd %s && agy --resume %s" % (quoted, sid)}]

    # ------------------------------------------------------------------ search

    def search(self, query, project=None, deep=False, max_sessions=100, per_session=5):
        needle = (query or "").strip().lower()
        if not needle:
            return {"results": [], "truncated": False}
        results = []
        truncated = False
        for s in self.list_sessions(project):
            tpath = self._transcript_file(s["id"])
            hits, count = [], 0
            if tpath is not None:
                try:
                    for rec in agy_parsing.iter_records(tpath):
                        for role, text in agy_parsing.searchable_texts(rec, deep):
                            low = text.lower()
                            pos = low.find(needle)
                            if pos < 0:
                                continue
                            count += low.count(needle)
                            if len(hits) < per_session:
                                hits.append({
                                    "uuid": agy_parsing.step_uuid(rec),
                                    "role": role,
                                    "ts": rec.get("created_at"),
                                    "sidechain": False,
                                    "snippet": parsing.snippet(text, pos, len(needle)),
                                })
                except OSError:
                    continue
            meta_hit = (
                needle in (s["title"] or "").lower()
                or needle in (s.get("tag") or "").lower()
                or needle == s["id"].lower()
            )
            if hits or meta_hit:
                if len(results) >= max_sessions:
                    truncated = True
                    break
                results.append({
                    "id": s["id"], "project": s["project"], "title": s["title"],
                    "tag": s.get("tag"), "updated": s["updated"], "cwd": s.get("cwd"),
                    "count": count, "hits": hits, "meta_hit": meta_hit,
                })
        results.sort(key=lambda r: (r["meta_hit"], r["count"]), reverse=True)
        return {"results": results, "truncated": truncated}

    # ------------------------------------------------------------------ rename / tag

    def _write_annotation(self, sid, *, title=..., tags=...):
        self._validate_sid(sid)
        if not self._session_exists(sid):
            raise StoreError("会话不存在", 404)
        self.annotations_dir.mkdir(parents=True, exist_ok=True)
        path = self.annotations_dir / (sid + ".pbtxt")
        old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        new = agy_parsing.update_pbtxt_annotations(old, title=title, tags=tags)
        tmp = path.with_name(path.name + ".cm-tmp")
        tmp.write_bytes(new.encode("utf-8"))
        os.replace(str(tmp), str(path))

    def rename(self, project, sid, title):
        title = " ".join(str(title or "").split())
        if not title:
            raise StoreError("标题不能为空")
        if len(title) > 200:
            raise StoreError("标题过长 (最多 200 字)")
        self._write_annotation(sid, title=title)

    def set_tag(self, project, sid, tag):
        raw = str(tag or "").strip()
        if len(raw) > 60:
            raise StoreError("标签过长 (最多 60 字)")
        tags = []
        for part in re.split(r"[,，]+", raw):
            part = " ".join(part.split())
            if part and part not in tags:
                tags.append(part)
        self._write_annotation(sid, tags=tags)

    # ------------------------------------------------------------------ delete / trash

    def related_paths(self, project, sid):
        self._validate_sid(sid)
        paths = [
            self.brain_dir / sid,
            self.conversations_dir / (sid + ".db"),
            self.conversations_dir / (sid + ".db-wal"),
            self.conversations_dir / (sid + ".db-shm"),
            self.conversations_dir / (sid + ".db.bak"),
            self.conversations_dir / (sid + ".pb"),
            self.annotations_dir / (sid + ".pbtxt"),
            self.presence_dir / (sid + ".lock"),
        ]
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
            if items:
                manifest = {
                    "id": entry_id, "source": self.source, "kind": kind,
                    "label": label, "info": info,
                    "deleted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "claude_dir": str(self.root), "root": str(self.root),
                    "items": items,
                }
                (edir / "manifest.json").write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                remove_path(edir)
        return entry_id

    def delete_sessions(self, items, permanent=False):
        db_meta, parents = self._read_db_meta()
        hist_ws = self._history_workspaces()
        running = self.running_sessions(db_meta)
        results = []
        for item in items:
            project, sid = item.get("project"), item.get("id")
            try:
                self._validate_sid(sid)
                if not self._session_exists(sid):
                    raise StoreError("会话不存在", 404)
                if sid in running:
                    raise StoreError("会话正在运行 (%s)，请先退出该 AGY 会话" % running[sid].get("status", "running"))
                entry = self._build_entry(sid, db_meta, parents, hist_ws, running, {})
                title = entry["title"] or sid
                paths = self.related_paths(project, sid)
                with self._lock:
                    if permanent:
                        for p in paths:
                            remove_path(p)
                    else:
                        self._to_trash(
                            "session", title,
                            {"project": entry["project"], "session_id": sid, "cwd": entry.get("cwd")},
                            paths,
                        )
                    tpath = self._transcript_file(sid)
                    if tpath is not None:
                        self._summary_cache.pop(str(tpath), None)
                results.append({"project": project, "id": sid, "ok": True})
            except (StoreError, OSError) as exc:
                results.append({"project": project, "id": sid, "ok": False, "error": str(exc)})
        return results

    def delete_project(self, project, permanent=False):
        if not isinstance(project, str) or not project or project in (".", "..") \
                or "/" in project or "\\" in project or "\x00" in project:
            raise StoreError("非法的项目名")
        entries, _db_meta, children_map, running = self._collect_sessions()
        matched = [e for e in entries if e["project"] == project]
        if not matched:
            raise StoreError("项目不存在: %s" % project, 404)

        all_sids = []
        seen_sids = set()
        queue = collections.deque(e["id"] for e in matched)
        while queue:
            sid = queue.popleft()
            if sid in seen_sids:
                continue
            seen_sids.add(sid)
            all_sids.append(sid)
            for cid in children_map.get(sid, []):
                if cid not in seen_sids:
                    queue.append(cid)

        live = [sid for sid in all_sids if sid in running]
        if live:
            raise StoreError("项目中有 %d 个正在运行的 AGY 会话，请先退出后再删除" % len(live))

        paths = []
        seen_paths = set()
        for sid in all_sids:
            for p in self.related_paths(project, sid):
                key = str(p)
                if key not in seen_paths:
                    seen_paths.add(key)
                    paths.append(p)

        proj_path = matched[0].get("cwd") or _DEFAULT_PROJECT_LABEL
        total_size = sum(path_size(p) for p in paths)
        with self._lock:
            if permanent:
                for p in paths:
                    remove_path(p)
            else:
                self._to_trash(
                    "project", proj_path,
                    {"project": project, "path": proj_path,
                     "sessions": len(matched), "total_conversations": len(all_sids)},
                    paths,
                )
            self._summary_cache.clear()
            self._transcript_cache.clear()
        return {"project": project, "path": proj_path, "sessions": len(matched),
                "total_conversations": len(all_sids), "size": total_size}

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
            orig_root = m.get("root") or m.get("claude_dir", "")
            m["foreign"] = os.path.normcase(orig_root) != os.path.normcase(str(self.root))
            entries.append(m)
        return entries

    def _trash_entry(self, entry_id):
        if not isinstance(entry_id, str) or not _TRASH_RE.match(entry_id):
            raise StoreError("非法的回收站条目")
        edir = self.trash_dir / entry_id
        if not (edir / "manifest.json").is_file():
            raise StoreError("回收站条目不存在", 404)
        return edir

    def _allowed_restore_target(self, orig):
        bases = [self.root, self.config_dir]
        if self.agents_dir is not None:
            bases.append(self.agents_dir)
        return any(_within(b, orig) for b in bases)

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
                    continue
                if not self._allowed_restore_target(orig):
                    problems.append("%s 不在当前 AGY 目录内" % orig)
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
        orphans = self.find_orphans()
        trash = self.list_trash()
        return {
            "usage": usage,
            "total": sum(u["size"] for u in usage),
            "cleanup_period_days": None,
            "orphans": orphans,
            "orphan_size": sum(o["size"] for o in orphans),
            "trash_size": sum(t["size"] for t in trash),
            "trash_count": len(trash),
            "trash_dir": str(self.trash_dir),
        }

    def find_orphans(self, min_age_seconds=3600):
        """Find leftover AGY files whose conversation no longer exists."""
        known = set()
        if self.conversations_dir.is_dir():
            for f in self.conversations_dir.glob("*.db"):
                if f.is_file() and _SID_RE.match(f.stem):
                    known.add(f.stem)
        if self.brain_dir.is_dir():
            for d in self.brain_dir.iterdir():
                if d.is_dir() and _SID_RE.match(d.name) and self._transcript_file(d.name) is not None:
                    known.add(d.name)
        known.update(self.running_sessions())

        now = time.time()
        found = []

        def consider(p, reason):
            try:
                if now - p.stat().st_mtime < min_age_seconds:
                    return
            except OSError:
                return
            found.append({
                "path": str(p),
                "rel": p.relative_to(self.root).as_posix(),
                "reason": reason,
                "size": path_size(p),
            })

        if self.annotations_dir.is_dir():
            for f in self.annotations_dir.glob("*.pbtxt"):
                if f.stem not in known:
                    consider(f, "annotations")
        if self.presence_dir.is_dir():
            for f in self.presence_dir.glob("*.lock"):
                if f.stem not in known:
                    consider(f, "presence")
        if self.brain_dir.is_dir():
            for d in self.brain_dir.iterdir():
                if d.is_dir() and _SID_RE.match(d.name) and d.name not in known:
                    consider(d, "brain (无对话与转录)")
        if self.conversations_dir.is_dir():
            for f in self.conversations_dir.glob("*.db.bak"):
                consider(f, "compact 备份")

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

    # ------------------------------------------------------------------ config files

    def _file_entries(self):
        """Return list of ``(virtual_path, real_path, group, deletable, display_name)``."""
        items = []

        def add(vpath, p, group, deletable=True, creatable=False, display_name=None):
            if p.is_file() or creatable:
                items.append((vpath, p, group, deletable, display_name))

        add("config/GEMINI.md", self.config_dir / "GEMINI.md", "全局配置", deletable=False, creatable=True)
        add("config/AGENTS.md", self.config_dir / "AGENTS.md", "全局配置", deletable=False)
        for name in ("GEMINI.md", "AGENTS.md"):
            add("gemini/" + name, self.root.parent / name, "全局配置", deletable=False,
                display_name="~/.gemini/" + name)
        add("cli/settings.json", self.root / "settings.json", "全局配置", deletable=False, creatable=True)

        if self.config_dir.is_dir():
            for name in ("config.json", "mcp_config.json", "hooks.json", "plugins.json", "skills.json"):
                add("config/" + name, self.config_dir / name, "全局配置", deletable=False)
            for sub, group in (("agents", "Agents"), ("rules", "Rules"), ("workflows", "Workflows")):
                d = self.config_dir / sub
                if d.is_dir():
                    for p in sorted(d.rglob("*.md")):
                        rel = p.relative_to(self.config_dir).as_posix()
                        add("config/" + rel, p, group, deletable=True)
            skills_dir = self.config_dir / "skills"
            if skills_dir.is_dir():
                for p in sorted(skills_dir.glob("*/SKILL.md")):
                    rel = p.relative_to(self.config_dir).as_posix()
                    add("config/" + rel, p, "Skills", deletable=True)
            plugins_dir = self.config_dir / "plugins"
            if plugins_dir.is_dir():
                for p in sorted(plugins_dir.glob("*/plugin.json")):
                    rel = p.relative_to(self.config_dir).as_posix()
                    add("config/" + rel, p, "Plugins", deletable=True,
                        display_name=p.parent.name + "/plugin.json")
            proj_dir = self.config_dir / "projects"
            if proj_dir.is_dir():
                for p in sorted(proj_dir.glob("*.json")):
                    add("config/projects/" + p.name, p, "Projects", deletable=True)

        if self.agents_dir is not None and (self.agents_dir / "skills").is_dir():
            for p in sorted((self.agents_dir / "skills").glob("*/SKILL.md")):
                rel = p.relative_to(self.agents_dir).as_posix()
                add("agents/" + rel, p, "Skills", deletable=True)

        return items

    @staticmethod
    def _file_meta(vpath, p, group, deletable, display_name=None):
        name = display_name or (p.parent.name + "/SKILL.md" if p.name == "SKILL.md" else p.name)
        if p.is_file():
            st = p.stat()
            return {
                "path": vpath, "group": group, "name": name,
                "size": st.st_size, "mtime": _iso_from_mtime(st.st_mtime),
                "deletable": deletable, "exists": True,
            }
        return {
            "path": vpath, "group": group, "name": name,
            "size": 0, "mtime": None, "deletable": False, "exists": False,
        }

    def list_files(self):
        files = []
        for vpath, p, group, deletable, display_name in self._file_entries():
            try:
                files.append(self._file_meta(vpath, p, group, deletable, display_name))
            except OSError:
                continue
        return files

    def _allowed_file(self, rel):
        if not isinstance(rel, str):
            raise StoreError("非法路径")
        for vpath, p, group, deletable, display_name in self._file_entries():
            if vpath == rel:
                return p, self._file_meta(vpath, p, group, deletable, display_name)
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

        tp = cfg.get("toolPermission")
        bypass_explicit = isinstance(tp, str) and bool(tp)
        bypass_enabled = tp == "always-proceed"

        return {
            "settings_path": "cli/settings.json",
            "exists": exists,
            "error": err,
            "options": [
                {
                    "key": "bypass_permissions",
                    "label": "Bypass 权限模式",
                    "description": "在 settings.json 中设置 toolPermission = \"always-proceed\"，自动批准工具与命令执行（显式 deny 规则仍生效；仅建议在受信任或隔离环境开启）",
                    "supported": True,
                    "danger": True,
                    "config_key": "toolPermission",
                    "enabled": bypass_enabled,
                    "explicit": bypass_explicit,
                    "current_value": tp if bypass_explicit else "request-review",
                },
                {
                    "key": "auto_memory",
                    "label": "自动记忆",
                    "description": "AGY CLI 暂无原生自动记忆配置开关；跨会话持久化规则请编辑 GEMINI.md / Rules 或在 CLI 中使用 /learn",
                    "supported": False,
                    "danger": False,
                    "config_key": None,
                    "enabled": False,
                    "explicit": False,
                    "current_value": None,
                },
            ],
        }

    def update_setting(self, key, enabled):
        if not isinstance(enabled, bool):
            raise StoreError("enabled 必须是布尔值")
        if key == "auto_memory":
            raise StoreError("AGY CLI 暂不支持原生自动记忆配置开关")
        if key != "bypass_permissions":
            raise StoreError("未知的配置项: %s" % key)
        path = self.root / "settings.json"
        with self._lock:
            data, _exists, err = load_json_object(path)
            if err:
                raise StoreError("无法修改 settings.json：%s" % err)
            if enabled:
                data["toolPermission"] = "always-proceed"
            else:
                if data.get("toolPermission") == "always-proceed":
                    data.pop("toolPermission", None)
            write_json_object(path, data)
        return self.get_settings()
