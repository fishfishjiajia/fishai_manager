"""HTTP server and JSON API (standard library only)."""
from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import socket
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import __version__, parsing
from .agy_store import AgyStore
from .mcp_manager import McpManager
from .skill_manager import SkillManager
from .store import Store, StoreError

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Explicit types: on Windows ``mimetypes`` reads the registry and may map .js to text/plain.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}
MAX_BODY = 20 * 1024 * 1024


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True
    # SO_REUSEADDR on Windows lets two servers bind the same port; keep it off there.
    allow_reuse_address = os.name != "nt"

    def __init__(self, addr, store, token, allowed_hosts, stores=None, default_source=None):
        super().__init__(addr, Handler)
        if stores:
            self.stores = dict(stores)
        else:
            key = getattr(store, "source", "claude")
            self.stores = {key: store}
        self.default_source = default_source or next(iter(self.stores))
        self.store = self.stores[self.default_source]
        self.mcp = McpManager(
            claude_store=self.stores.get("claude"),
            agy_store=self.stores.get("agy"),
            data_dir=self.store.data_dir,
        )
        self.skills = SkillManager(
            claude_store=self.stores.get("claude"),
            agy_store=self.stores.get("agy"),
            data_dir=self.store.data_dir,
        )
        self.token = token
        self.allowed_hosts = allowed_hosts


class Handler(BaseHTTPRequestHandler):
    server_version = "FishAIManager/" + __version__
    verbose = False

    # ------------------------------------------------------------------ plumbing

    def log_message(self, fmt, *args):
        if self.verbose:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, ctype, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status, message):
        self._json({"error": message}, status)

    def _host_ok(self):
        allowed = self.server.allowed_hosts
        if allowed is None:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            host = host[1:].split("]")[0]
        else:
            host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return host in allowed

    def _query(self):
        qs = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        return {k: v[-1] for k, v in qs.items()}

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise StoreError("请求体过大", 413)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise StoreError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise StoreError("请求体必须是 JSON 对象")
        return data

    def _dispatch(self, routes):
        if not self._host_ok():
            return self._error(403, "Host 不被允许")
        path = urlsplit(self.path).path
        handler = routes.get(path)
        try:
            if handler is not None:
                return handler(self)
            if self.command in ("GET", "HEAD"):
                return self._static(path)
            return self._error(404, "Not found")
        except StoreError as exc:
            return self._error(exc.status, str(exc))
        except PermissionError as exc:
            return self._error(409, "文件被占用或无权限: %s" % exc)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # pragma: no cover - last resort
            traceback.print_exc()
            return self._error(500, "%s: %s" % (type(exc).__name__, exc))

    def do_GET(self):
        self._dispatch(GET_ROUTES)

    def do_HEAD(self):
        self._dispatch(GET_ROUTES)

    def do_POST(self):
        # Browsers cannot attach custom headers cross-origin without a CORS preflight,
        # which this server never approves, so the token stops CSRF from other sites.
        if not secrets.compare_digest(self.headers.get("X-CM-Token", ""), self.server.token):
            return self._error(403, "缺少或错误的令牌，请刷新页面")
        self._dispatch(POST_ROUTES)

    def _static(self, path):
        if path in ("/", "/index.html"):
            html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
            html = html.replace("__CM_TOKEN__", self.server.token)
            return self._send(200, html.encode("utf-8"), CONTENT_TYPES[".html"])
        name = path[len("/static/"):] if path.startswith("/static/") else None
        if not name or "/" in name or "\\" in name or name.startswith("."):
            return self._error(404, "Not found")
        f = STATIC_DIR / name
        if not f.is_file() or f.suffix not in CONTENT_TYPES:
            return self._error(404, "Not found")
        return self._send(200, f.read_bytes(), CONTENT_TYPES[f.suffix])

    def get_store(self, source=None):
        key = source or self._query().get("source") or self.server.default_source
        if key not in self.server.stores:
            raise StoreError("未知的数据源: %s" % key, 400)
        return self.server.stores[key]

    @property
    def store(self):
        return self.get_store()


# ---------------------------------------------------------------------- GET handlers

def api_overview(h):
    store = h.store
    sources = []
    for sid, st in h.server.stores.items():
        sources.append({
            "id": sid,
            "label": getattr(st, "source_label", sid),
            "root": str(st.root),
            "exists": st.root.is_dir(),
        })
    h._json({
        "version": __version__,
        "source": getattr(store, "source", h.server.default_source),
        "source_label": getattr(store, "source_label", "Claude Code"),
        "assistant_name": getattr(store, "assistant_name", "Claude"),
        "cli_name": getattr(store, "cli_name", "claude"),
        "sources": sources,
        "claude_dir": str(store.root), "root_dir": str(store.root),
        "data_dir": str(store.data_dir),
        "exists": store.root.is_dir(), "platform": platform.system(), "os_name": os.name,
        "projects": store.list_projects(),
    })


def api_sessions(h):
    q = h._query()
    h._json({"sessions": h.store.list_sessions(q.get("project") or None)})


def api_session(h):
    q = h._query()
    h._json(h.store.session_detail(q.get("project"), q.get("id"), q.get("agent") or None))


def api_record(h):
    q = h._query()
    h._json(h.store.record(q.get("project"), q.get("id"), q.get("uuid"), q.get("agent") or None))


def api_export(h):
    q = h._query()
    project, sid, agent = q.get("project"), q.get("id"), q.get("agent") or None
    store = h.store
    name = sid + ("_" + agent if agent else "")
    if q.get("format") == "jsonl":
        try:
            path = store.session_path(project, sid, agent, prefer_full=True)
        except TypeError:
            path = store.session_path(project, sid, agent)
        body = path.read_bytes()
        ctype = "application/x-ndjson; charset=utf-8"
        fname = name + ".jsonl"
    else:
        detail = store.session_detail(project, sid, agent)
        s = detail["session"]
        meta = [("会话 ID", s["id"]), ("项目", s.get("cwd") or project), ("Git 分支", s.get("git_branch")),
                ("创建", s.get("created")), ("更新", s.get("updated")),
                ("模型", ", ".join(s.get("models") or [])), ("标签", s.get("tag")),
                ("子代理", agent)]
        text = parsing.to_markdown(s["title"], meta, detail["messages"],
                                   include_thinking=q.get("thinking") == "1",
                                   include_tools=q.get("tools") != "0",
                                   assistant_name=getattr(store, "assistant_name", "Claude"))
        body = text.encode("utf-8")
        ctype = "text/markdown; charset=utf-8"
        fname = name + ".md"
    disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (fname, quote(fname))
    h._send(200, body, ctype, {"Content-Disposition": disp})


def api_artifact(h):
    q = h._query()
    store = h.store
    if not hasattr(store, "read_artifact"):
        raise StoreError("当前数据源不支持 Artifact 查看", 404)
    meta, raw = store.read_artifact(q.get("project"), q.get("id"), q.get("name"))
    if q.get("download") == "1":
        fname = Path(meta["name"]).name
        disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (fname, quote(fname))
        h._send(200, raw, "application/octet-stream", {"Content-Disposition": disp})
    else:
        h._json(meta)


def api_search(h):
    q = h._query()
    h._json(h.store.search(q.get("q", ""), q.get("project") or None, deep=q.get("deep") == "1"))


def api_trash(h):
    h._json({"entries": h.store.list_trash(), "trash_dir": str(h.store.trash_dir)})


def api_storage(h):
    h._json(h.store.storage_report())


def api_files(h):
    h._json({"files": h.store.list_files()})


def api_file(h):
    h._json(h.store.read_file(h._query().get("path")))


def api_settings(h):
    h._json(h.store.get_settings())


def api_mcp(h):
    h._json(h.server.mcp.list_mcp())


def api_skills(h):
    h._json(h.server.skills.list_skills())


def api_skill_detail(h):
    h._json(h.server.skills.get_skill(h._query().get("name")))


# ---------------------------------------------------------------------- POST handlers

def api_rename(h):
    b = h._body()
    h.get_store(b.get("source")).rename(b.get("project"), b.get("id"), b.get("title"))
    h._json({"ok": True})


def api_tag(h):
    b = h._body()
    store = h.get_store(b.get("source"))
    items = b.get("items") or [{"project": b.get("project"), "id": b.get("id")}]
    results = []
    for it in items:
        try:
            store.set_tag(it.get("project"), it.get("id"), b.get("tag"))
            results.append({"id": it.get("id"), "ok": True})
        except (StoreError, OSError) as exc:
            results.append({"id": it.get("id"), "ok": False, "error": str(exc)})
    h._json({"results": results})


def api_delete(h):
    b = h._body()
    store = h.get_store(b.get("source"))
    items = b.get("items")
    if not isinstance(items, list) or not items:
        raise StoreError("没有要删除的会话")
    h._json({"results": store.delete_sessions(items, permanent=bool(b.get("permanent")))})


def api_project_delete(h):
    b = h._body()
    store = h.get_store(b.get("source"))
    res = store.delete_project(b.get("project"), permanent=bool(b.get("permanent")))
    h._json({"ok": True, **res})


def api_trash_restore(h):
    b = h._body()
    h._json({"problems": h.get_store(b.get("source")).restore(b.get("id"))})


def api_trash_purge(h):
    b = h._body()
    store = h.get_store(b.get("source"))
    ids = [e["id"] for e in store.list_trash()] if b.get("all") else [b.get("id")]
    for entry_id in ids:
        store.purge(entry_id)
    h._json({"purged": len(ids)})


def api_orphans_clean(h):
    b = h._body()
    h._json({"cleaned": h.get_store(b.get("source")).clean_orphans(b.get("items"))})


def api_file_save(h):
    b = h._body()
    h.get_store(b.get("source")).write_file(b.get("path"), b.get("content"))
    h._json({"ok": True})


def api_file_delete(h):
    b = h._body()
    h.get_store(b.get("source")).delete_file(b.get("path"))
    h._json({"ok": True})


def api_settings_update(h):
    b = h._body()
    h._json(h.get_store(b.get("source")).update_setting(b.get("key"), b.get("enabled")))


def api_mcp_toggle(h):
    b = h._body()
    h._json(h.server.mcp.toggle(b.get("name"), b.get("target"), b.get("enabled")))


def api_mcp_save(h):
    h._json(h.server.mcp.save(h._body()))


def api_mcp_delete(h):
    b = h._body()
    h._json(h.server.mcp.delete(
        b.get("name"),
        targets=b.get("targets"),
        scope=b.get("scope") or "global",
        project_path=b.get("project_path"),
    ))


def api_mcp_promote(h):
    b = h._body()
    h._json(h.server.mcp.promote_local(
        b.get("name"),
        b.get("project_path"),
        enable_claude=bool(b.get("enable_claude", True)),
        enable_agy=bool(b.get("enable_agy", False)),
        remove_local=bool(b.get("remove_local", False)),
    ))


def api_skills_toggle(h):
    b = h._body()
    h._json(h.server.skills.toggle(b.get("name"), b.get("target"), b.get("enabled")))


def api_skills_save(h):
    h._json(h.server.skills.save(h._body()))


def api_skills_delete(h):
    b = h._body()
    h._json(h.server.skills.delete(b.get("name"), targets=b.get("targets")))


GET_ROUTES = {
    "/api/overview": api_overview, "/api/sessions": api_sessions, "/api/session": api_session,
    "/api/record": api_record, "/api/export": api_export, "/api/artifact": api_artifact,
    "/api/search": api_search, "/api/trash": api_trash, "/api/storage": api_storage,
    "/api/files": api_files, "/api/file": api_file, "/api/settings": api_settings,
    "/api/mcp": api_mcp, "/api/skills": api_skills, "/api/skill": api_skill_detail,
}
POST_ROUTES = {
    "/api/session/rename": api_rename, "/api/session/tag": api_tag,
    "/api/sessions/delete": api_delete, "/api/project/delete": api_project_delete,
    "/api/trash/restore": api_trash_restore,
    "/api/trash/purge": api_trash_purge, "/api/orphans/clean": api_orphans_clean,
    "/api/file/save": api_file_save, "/api/file/delete": api_file_delete,
    "/api/settings": api_settings_update,
    "/api/mcp/toggle": api_mcp_toggle, "/api/mcp/save": api_mcp_save,
    "/api/mcp/delete": api_mcp_delete, "/api/mcp/promote": api_mcp_promote,
    "/api/skills/toggle": api_skills_toggle, "/api/skills/save": api_skills_save,
    "/api/skills/delete": api_skills_delete,
}


# ---------------------------------------------------------------------- entry point

def make_server(store, host="127.0.0.1", port=8765, port_tries=20, token=None,
                stores=None, default_source=None):
    token = token or secrets.token_urlsafe(24)
    if host in ("0.0.0.0", "::", ""):
        allowed = None  # LAN mode: any Host header (token still protects writes)
    else:
        allowed = {"localhost", "127.0.0.1", "::1", host.lower(), socket.gethostname().lower()}
    last_exc = None
    for p in range(port, port + max(1, port_tries)):
        try:
            return ApiServer((host, p), store, token, allowed,
                             stores=stores, default_source=default_source)
        except OSError as exc:
            last_exc = exc
    raise SystemExit("无法监听端口 %d-%d: %s" % (port, port + port_tries - 1, last_exc))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="fishai-manager",
                                 description="FishAI Manager - Claude Code & Antigravity (AGY) session manager (web UI)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="listen address (default 127.0.0.1; 0.0.0.0 exposes it to the LAN)")
    ap.add_argument("--port", type=int, default=8765, help="port (default 8765, next free one is used)")
    ap.add_argument("--claude-dir", help="Claude config dir (default $CLAUDE_CONFIG_DIR or ~/.claude)")
    ap.add_argument("--agy-dir", help="Antigravity CLI data dir (default $AGY_DATA_DIR or ~/.gemini/antigravity-cli)")
    ap.add_argument("--source", choices=("auto", "claude", "agy"), default="auto",
                    help="default data source on startup (default auto)")
    ap.add_argument("--data-dir", help="where the recycle bin lives (default ~/.fishai-manager)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser")
    ap.add_argument("--verbose", action="store_true", help="log every request")
    args = ap.parse_args(argv)

    claude_store = Store(args.claude_dir, args.data_dir)
    agy_store = AgyStore(args.agy_dir, args.data_dir)
    stores = {"claude": claude_store, "agy": agy_store}
    if args.source == "auto":
        default_source = "claude" if claude_store.root.is_dir() else (
            "agy" if agy_store.root.is_dir() else "claude"
        )
    else:
        default_source = args.source

    if not claude_store.root.is_dir() and not agy_store.root.is_dir():
        print("Warning: neither %s nor %s exists" % (claude_store.root, agy_store.root))
    Handler.verbose = args.verbose
    server = make_server(stores[default_source], args.host, args.port,
                         stores=stores, default_source=default_source)
    port = server.server_address[1]
    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "", "::") else args.host
    url = "http://%s:%d/" % (shown_host, port)
    print("FishAI Manager %s" % __version__)
    print("  Claude dir  : %s%s" % (claude_store.root, "" if claude_store.root.is_dir() else " (missing)"))
    print("  AGY dir     : %s%s" % (agy_store.root, "" if agy_store.root.is_dir() else " (missing)"))
    print("  recycle bin : %s" % claude_store.data_dir)
    print("  open        : %s" % url)
    if args.host in ("0.0.0.0", "", "::"):
        print("  WARNING: listening on all interfaces; anyone on the network can read your sessions.")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
