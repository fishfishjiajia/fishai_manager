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

    def __init__(self, addr, store, token, allowed_hosts):
        super().__init__(addr, Handler)
        self.store = store
        self.token = token
        self.allowed_hosts = allowed_hosts


class Handler(BaseHTTPRequestHandler):
    server_version = "ClaudeManager/" + __version__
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

    @property
    def store(self):
        return self.server.store


# ---------------------------------------------------------------------- GET handlers

def api_overview(h):
    store = h.store
    h._json({
        "version": __version__, "claude_dir": str(store.root), "data_dir": str(store.data_dir),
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
    path = store.session_path(project, sid, agent)
    name = sid + ("_" + agent if agent else "")
    if q.get("format") == "jsonl":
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
                                   include_tools=q.get("tools") != "0")
        body = text.encode("utf-8")
        ctype = "text/markdown; charset=utf-8"
        fname = name + ".md"
    disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (fname, quote(fname))
    h._send(200, body, ctype, {"Content-Disposition": disp})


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


# ---------------------------------------------------------------------- POST handlers

def api_rename(h):
    b = h._body()
    h.store.rename(b.get("project"), b.get("id"), b.get("title"))
    h._json({"ok": True})


def api_tag(h):
    b = h._body()
    items = b.get("items") or [{"project": b.get("project"), "id": b.get("id")}]
    results = []
    for it in items:
        try:
            h.store.set_tag(it.get("project"), it.get("id"), b.get("tag"))
            results.append({"id": it.get("id"), "ok": True})
        except (StoreError, OSError) as exc:
            results.append({"id": it.get("id"), "ok": False, "error": str(exc)})
    h._json({"results": results})


def api_delete(h):
    b = h._body()
    items = b.get("items")
    if not isinstance(items, list) or not items:
        raise StoreError("没有要删除的会话")
    h._json({"results": h.store.delete_sessions(items, permanent=bool(b.get("permanent")))})


def api_trash_restore(h):
    b = h._body()
    h._json({"problems": h.store.restore(b.get("id"))})


def api_trash_purge(h):
    b = h._body()
    ids = [e["id"] for e in h.store.list_trash()] if b.get("all") else [b.get("id")]
    for entry_id in ids:
        h.store.purge(entry_id)
    h._json({"purged": len(ids)})


def api_orphans_clean(h):
    b = h._body()
    h._json({"cleaned": h.store.clean_orphans(b.get("items"))})


def api_file_save(h):
    b = h._body()
    h.store.write_file(b.get("path"), b.get("content"))
    h._json({"ok": True})


def api_file_delete(h):
    b = h._body()
    h.store.delete_file(b.get("path"))
    h._json({"ok": True})


GET_ROUTES = {
    "/api/overview": api_overview, "/api/sessions": api_sessions, "/api/session": api_session,
    "/api/record": api_record, "/api/export": api_export, "/api/search": api_search,
    "/api/trash": api_trash, "/api/storage": api_storage, "/api/files": api_files,
    "/api/file": api_file,
}
POST_ROUTES = {
    "/api/session/rename": api_rename, "/api/session/tag": api_tag,
    "/api/sessions/delete": api_delete, "/api/trash/restore": api_trash_restore,
    "/api/trash/purge": api_trash_purge, "/api/orphans/clean": api_orphans_clean,
    "/api/file/save": api_file_save, "/api/file/delete": api_file_delete,
}


# ---------------------------------------------------------------------- entry point

def make_server(store, host="127.0.0.1", port=8765, port_tries=20, token=None):
    token = token or secrets.token_urlsafe(24)
    if host in ("0.0.0.0", "::", ""):
        allowed = None  # LAN mode: any Host header (token still protects writes)
    else:
        allowed = {"localhost", "127.0.0.1", "::1", host.lower(), socket.gethostname().lower()}
    last_exc = None
    for p in range(port, port + max(1, port_tries)):
        try:
            return ApiServer((host, p), store, token, allowed)
        except OSError as exc:
            last_exc = exc
    raise SystemExit("无法监听端口 %d-%d: %s" % (port, port + port_tries - 1, last_exc))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="claude-manager",
                                 description="Claude Code session manager (web UI)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="listen address (default 127.0.0.1; 0.0.0.0 exposes it to the LAN)")
    ap.add_argument("--port", type=int, default=8765, help="port (default 8765, next free one is used)")
    ap.add_argument("--claude-dir", help="Claude config dir (default $CLAUDE_CONFIG_DIR or ~/.claude)")
    ap.add_argument("--data-dir", help="where the recycle bin lives (default ~/.claude-manager)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser")
    ap.add_argument("--verbose", action="store_true", help="log every request")
    args = ap.parse_args(argv)

    store = Store(args.claude_dir, args.data_dir)
    if not store.root.is_dir():
        print("Warning: %s does not exist" % store.root)
    Handler.verbose = args.verbose
    server = make_server(store, args.host, args.port)
    port = server.server_address[1]
    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "", "::") else args.host
    url = "http://%s:%d/" % (shown_host, port)
    print("Claude Manager %s" % __version__)
    print("  .claude dir : %s" % store.root)
    print("  recycle bin : %s" % store.trash_dir)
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
