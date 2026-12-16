"""Cross-CLI MCP server scanner, registry, and synchronizer (Claude Code & AGY)."""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

from .store import StoreError, load_json_object

_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_VALID_TRANSPORTS = ("stdio", "http", "sse", "ws")
_AGY_SUPPORTED_TRANSPORTS = ("stdio", "http")


def _write_json_atomic(path, data, private=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = path.with_name(path.name + ".cm-tmp")
    tmp.write_bytes(content)
    if private and os.name != "nt":
        try:
            os.chmod(str(tmp), 0o600)
        except OSError:
            pass
    os.replace(str(tmp), str(path))


def detect_transport(raw):
    if not isinstance(raw, dict):
        return "stdio"
    t = str(raw.get("type") or "").strip().lower()
    if t == "stdio":
        return "stdio"
    if t in ("http", "streamable-http", "streamablehttp"):
        return "http"
    if t == "sse":
        return "sse"
    if t in ("ws", "websocket"):
        return "ws"
    if raw.get("command"):
        return "stdio"
    if raw.get("url") or raw.get("serverUrl"):
        return "http"
    return "stdio"


def normalize_server(raw):
    """Normalize a raw Claude Code or AGY MCP server object into a canonical dict."""
    if not isinstance(raw, dict):
        raw = {}
    transport = detect_transport(raw)
    out = {"transport": transport}
    if transport == "stdio":
        out["command"] = str(raw.get("command") or "").strip()
        args = raw.get("args")
        out["args"] = [str(a) for a in args] if isinstance(args, list) else []
        env = raw.get("env")
        out["env"] = {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}
        out["url"] = ""
        out["headers"] = {}
    else:
        out["command"] = ""
        out["args"] = []
        out["env"] = {}
        out["url"] = str(raw.get("url") or raw.get("serverUrl") or "").strip()
        headers = raw.get("headers")
        out["headers"] = {str(k): str(v) for k, v in headers.items()} if isinstance(headers, dict) else {}
    timeout = raw.get("timeout")
    if isinstance(timeout, int) and not isinstance(timeout, bool) and timeout > 0:
        out["timeout"] = timeout
    return out


def _core_signature(cfg):
    return (
        cfg.get("transport"),
        cfg.get("command", ""),
        tuple(cfg.get("args") or ()),
        tuple(sorted((cfg.get("env") or {}).items())),
        cfg.get("url", ""),
        tuple(sorted((cfg.get("headers") or {}).items())),
    )


def validate_server_name(name):
    if not isinstance(name, str) or not _SERVER_NAME_RE.match(name.strip()):
        raise StoreError("服务器名称不合法（仅允许字母、数字、下划线、点或连字符，且不能以符号开头）")
    return name.strip()


def validate_server_config(payload):
    transport = str(payload.get("transport") or "stdio").strip().lower()
    if transport in ("streamable-http", "streamablehttp"):
        transport = "http"
    if transport not in _VALID_TRANSPORTS:
        raise StoreError("不支持的传输协议: %s" % transport)
    if transport == "stdio":
        command = str(payload.get("command") or "").strip()
        if not command:
            raise StoreError("Stdio 类型必须填写命令 (command)")
        raw_args = payload.get("args")
        if raw_args is None:
            args = []
        elif isinstance(raw_args, list):
            args = [str(a) for a in raw_args if str(a) != ""]
        else:
            raise StoreError("args 必须是字符串数组")
        raw_env = payload.get("env")
        if raw_env is None:
            env = {}
        elif isinstance(raw_env, dict):
            env = {str(k).strip(): str(v) for k, v in raw_env.items() if str(k).strip()}
        else:
            raise StoreError("env 必须是键值对对象")
        cfg = {
            "transport": "stdio",
            "command": command,
            "args": args,
            "env": env,
            "url": "",
            "headers": {},
        }
    else:
        url = str(payload.get("url") or "").strip()
        if not url:
            raise StoreError("远程服务必须填写 URL")
        raw_headers = payload.get("headers")
        if raw_headers is None:
            headers = {}
        elif isinstance(raw_headers, dict):
            headers = {str(k).strip(): str(v) for k, v in raw_headers.items() if str(k).strip()}
        else:
            raise StoreError("headers 必须是键值对对象")
        cfg = {
            "transport": transport,
            "command": "",
            "args": [],
            "env": {},
            "url": url,
            "headers": headers,
        }
    timeout = payload.get("timeout")
    if timeout is not None and timeout != "":
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            raise StoreError("timeout 必须是正整数（毫秒）")
        cfg["timeout"] = timeout
    return cfg


def to_claude_entry(cfg, existing=None):
    out = dict(existing) if isinstance(existing, dict) else {}
    out.pop("disabled", None)
    out.pop("serverUrl", None)
    transport = cfg["transport"]
    out["type"] = transport
    if transport == "stdio":
        out["command"] = cfg["command"]
        if cfg.get("args"):
            out["args"] = list(cfg["args"])
        else:
            out.pop("args", None)
        if cfg.get("env"):
            out["env"] = dict(cfg["env"])
        else:
            out.pop("env", None)
        out.pop("url", None)
        out.pop("headers", None)
    else:
        out["url"] = cfg["url"]
        if cfg.get("headers"):
            out["headers"] = dict(cfg["headers"])
        else:
            out.pop("headers", None)
        out.pop("command", None)
        out.pop("args", None)
        out.pop("env", None)
    if cfg.get("timeout"):
        out["timeout"] = cfg["timeout"]
    return out


def to_agy_entry(cfg, existing=None, disabled=False):
    transport = cfg["transport"]
    if transport not in _AGY_SUPPORTED_TRANSPORTS:
        raise StoreError(
            "Antigravity (AGY) 不支持 %s 传输协议，仅支持 stdio 和 Streamable HTTP（可通过 mcp-remote 作为 stdio 桥接）"
            % transport
        )
    out = dict(existing) if isinstance(existing, dict) else {}
    out.pop("type", None)
    out.pop("serverUrl", None)
    if transport == "stdio":
        out["command"] = cfg["command"]
        if cfg.get("args"):
            out["args"] = list(cfg["args"])
        else:
            out.pop("args", None)
        if cfg.get("env"):
            out["env"] = dict(cfg["env"])
        else:
            out.pop("env", None)
        out.pop("url", None)
        out.pop("headers", None)
    else:
        out["url"] = cfg["url"]
        if cfg.get("headers"):
            out["headers"] = dict(cfg["headers"])
        else:
            out.pop("headers", None)
        out.pop("command", None)
        out.pop("args", None)
        out.pop("env", None)
    if disabled:
        out["disabled"] = True
    else:
        out.pop("disabled", None)
    return out


def _display_target(cfg):
    if cfg.get("transport") == "stdio":
        parts = [cfg.get("command") or ""] + list(cfg.get("args") or [])
        return " ".join(p for p in parts if p)
    return cfg.get("url") or ""


class McpManager:
    """Unified MCP configuration manager spanning Claude Code and AGY."""

    def __init__(self, claude_store=None, agy_store=None, data_dir=None):
        self.claude_store = claude_store
        self.agy_store = agy_store
        base_data = data_dir or (
            claude_store.data_dir if claude_store is not None
            else (agy_store.data_dir if agy_store is not None else Path.home() / ".fishai-manager")
        )
        self.data_dir = Path(base_data).expanduser().resolve()
        self.registry_path = self.data_dir / "mcp-registry.json"
        self._lock = threading.RLock()

    @property
    def claude_path(self):
        return self.claude_store.mcp_config_path if self.claude_store is not None else None

    @property
    def agy_path(self):
        return self.agy_store.mcp_config_path if self.agy_store is not None else None

    def _load_claude(self):
        if self.claude_path is None:
            return None, False, None
        return load_json_object(self.claude_path)

    def _load_agy(self):
        if self.agy_path is None:
            return None, False, None
        return load_json_object(self.agy_path)

    def _load_registry(self):
        data, exists, err = load_json_object(self.registry_path)
        if err:
            return {}, exists, err
        servers = data.get("servers") if isinstance(data, dict) else {}
        if not isinstance(servers, dict):
            servers = {}
        return servers, exists, None

    def _save_registry(self, servers):
        _write_json_atomic(self.registry_path, {"servers": servers}, private=True)

    @staticmethod
    def _extract_servers(data):
        if not isinstance(data, dict):
            return {}
        raw = data.get("mcpServers")
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}

    @staticmethod
    def _extract_claude_local(data):
        if not isinstance(data, dict):
            return []
        projects = data.get("projects")
        if not isinstance(projects, dict):
            return []
        out = []
        for proj_path, pdata in sorted(projects.items()):
            if not isinstance(pdata, dict):
                continue
            servers = pdata.get("mcpServers")
            if not isinstance(servers, dict) or not servers:
                continue
            for name, raw in sorted(servers.items()):
                if not isinstance(name, str) or not isinstance(raw, dict):
                    continue
                cfg = normalize_server(raw)
                out.append({
                    "name": name,
                    "project_path": proj_path,
                    "config": cfg,
                    "summary": _display_target(cfg),
                })
        return out

    def list_mcp(self):
        with self._lock:
            claude_data, claude_exists, claude_err = self._load_claude()
            agy_data, agy_exists, agy_err = self._load_agy()
            reg_servers, _reg_exists, reg_err = self._load_registry()

            claude_map = self._extract_servers(claude_data) if not claude_err else {}
            agy_map = self._extract_servers(agy_data) if not agy_err else {}
            local_servers = self._extract_claude_local(claude_data) if not claude_err else []

            all_names = sorted(set(reg_servers) | set(claude_map) | set(agy_map))
            servers = []
            for name in all_names:
                c_raw = claude_map.get(name)
                a_raw = agy_map.get(name)
                r_raw = reg_servers.get(name)

                c_cfg = normalize_server(c_raw) if c_raw is not None else None
                a_cfg = normalize_server(a_raw) if a_raw is not None else None
                r_cfg = normalize_server(r_raw) if isinstance(r_raw, dict) else None

                # Prefer active CLI configs for canonical display, falling back to registry.
                primary = c_cfg or a_cfg or r_cfg
                if primary is None:
                    continue

                conflict = bool(
                    c_cfg is not None
                    and a_cfg is not None
                    and _core_signature(c_cfg) != _core_signature(a_cfg)
                )
                agy_supported = primary["transport"] in _AGY_SUPPORTED_TRANSPORTS
                agy_enabled = a_raw is not None and not bool(a_raw.get("disabled"))

                servers.append({
                    "name": name,
                    "config": primary,
                    "summary": _display_target(primary),
                    "conflict": conflict,
                    "targets": {
                        "claude": {
                            "available": self.claude_path is not None and claude_err is None,
                            "supported": True,
                            "present": c_raw is not None,
                            "enabled": c_raw is not None,
                            "config": c_cfg,
                        },
                        "agy": {
                            "available": self.agy_path is not None and agy_err is None,
                            "supported": agy_supported,
                            "present": a_raw is not None,
                            "enabled": agy_enabled,
                            "disabled_flag": bool(a_raw.get("disabled")) if a_raw is not None else False,
                            "config": a_cfg,
                        },
                    },
                    "in_registry": name in reg_servers,
                })

            return {
                "servers": servers,
                "local_servers": local_servers,
                "paths": {
                    "claude": str(self.claude_path) if self.claude_path else None,
                    "agy": str(self.agy_path) if self.agy_path else None,
                    "registry": str(self.registry_path),
                },
                "exists": {
                    "claude": claude_exists,
                    "agy": agy_exists,
                },
                "errors": {
                    "claude": claude_err,
                    "agy": agy_err,
                    "registry": reg_err,
                },
            }

    def toggle(self, name, target, enabled):
        name = validate_server_name(name)
        if target not in ("claude", "agy"):
            raise StoreError("未知的目标 CLI: %s" % target)
        if not isinstance(enabled, bool):
            raise StoreError("enabled 必须是布尔值")

        with self._lock:
            claude_data, _ce, claude_err = self._load_claude()
            agy_data, _ae, agy_err = self._load_agy()
            reg_servers, _re, reg_err = self._load_registry()
            if reg_err:
                raise StoreError("无法读取 MCP 仓库: %s" % reg_err)

            claude_map = self._extract_servers(claude_data) if not claude_err else {}
            agy_map = self._extract_servers(agy_data) if not agy_err else {}

            # Resolve canonical config from target CLI, other CLI, or registry.
            source_raw = (
                (claude_map.get(name) if target == "claude" else agy_map.get(name))
                or claude_map.get(name)
                or agy_map.get(name)
                or reg_servers.get(name)
            )
            if not isinstance(source_raw, dict):
                raise StoreError("MCP 服务器不存在: %s" % name, 404)
            cfg = normalize_server(source_raw)

            # Snapshot into registry so toggling off never loses the definition.
            if name not in reg_servers or (
                (target == "claude" and name in claude_map)
                or (target == "agy" and name in agy_map)
            ):
                reg_servers[name] = cfg
                self._save_registry(reg_servers)

            if target == "claude":
                if self.claude_path is None:
                    raise StoreError("未配置 Claude Code 数据目录")
                if claude_err:
                    raise StoreError("无法修改 %s：%s" % (self.claude_path.name, claude_err))
                servers = claude_data.get("mcpServers")
                if enabled:
                    if not isinstance(servers, dict):
                        servers = {}
                        claude_data["mcpServers"] = servers
                    servers[name] = to_claude_entry(cfg, servers.get(name))
                else:
                    if isinstance(servers, dict):
                        servers.pop(name, None)
                _write_json_atomic(self.claude_path, claude_data)
            else:
                if self.agy_path is None:
                    raise StoreError("未配置 AGY 数据目录")
                if agy_err:
                    raise StoreError("无法修改 %s：%s" % (self.agy_path.name, agy_err))
                servers = agy_data.get("mcpServers")
                if enabled:
                    if not isinstance(servers, dict):
                        servers = {}
                        agy_data["mcpServers"] = servers
                    servers[name] = to_agy_entry(cfg, servers.get(name), disabled=False)
                else:
                    if isinstance(servers, dict) and isinstance(servers.get(name), dict):
                        servers[name]["disabled"] = True
                _write_json_atomic(self.agy_path, agy_data, private=True)

        return self.list_mcp()

    def save(self, payload):
        if not isinstance(payload, dict):
            raise StoreError("请求体必须是对象")
        name = validate_server_name(payload.get("name"))
        orig = payload.get("original_name")
        orig = validate_server_name(orig) if orig else None
        cfg = validate_server_config(payload)
        targets = payload.get("targets") or {}
        if not isinstance(targets, dict):
            raise StoreError("targets 必须是对象")

        want_claude = bool(targets.get("claude"))
        want_agy = bool(targets.get("agy"))
        if want_agy and cfg["transport"] not in _AGY_SUPPORTED_TRANSPORTS:
            raise StoreError(
                "Antigravity (AGY) 不支持 %s 传输协议，仅支持 stdio 和 Streamable HTTP"
                % cfg["transport"]
            )

        with self._lock:
            claude_data, _ce, claude_err = self._load_claude()
            agy_data, _ae, agy_err = self._load_agy()
            reg_servers, _re, reg_err = self._load_registry()
            if reg_err:
                raise StoreError("无法读取 MCP 仓库: %s" % reg_err)
            if want_claude and claude_err:
                raise StoreError("无法修改 %s：%s" % (self.claude_path.name, claude_err))
            if want_agy and agy_err:
                raise StoreError("无法修改 %s：%s" % (self.agy_path.name, agy_err))

            # Update registry
            if orig and orig != name:
                reg_servers.pop(orig, None)
            reg_servers[name] = cfg
            self._save_registry(reg_servers)

            # Update Claude Code config
            if self.claude_path is not None and not claude_err:
                c_servers = claude_data.get("mcpServers")
                existing_c = None
                changed_c = False
                if isinstance(c_servers, dict):
                    if orig and orig != name and orig in c_servers:
                        existing_c = c_servers.pop(orig, None)
                        changed_c = True
                    if existing_c is None:
                        existing_c = c_servers.get(name)
                if want_claude:
                    if not isinstance(c_servers, dict):
                        c_servers = {}
                        claude_data["mcpServers"] = c_servers
                    c_servers[name] = to_claude_entry(cfg, existing_c)
                    changed_c = True
                elif isinstance(c_servers, dict) and name in c_servers:
                    c_servers.pop(name, None)
                    changed_c = True
                if changed_c:
                    _write_json_atomic(self.claude_path, claude_data)

            # Update AGY config
            if self.agy_path is not None and not agy_err:
                a_servers = agy_data.get("mcpServers")
                existing_a = None
                changed_a = False
                if isinstance(a_servers, dict):
                    if orig and orig != name and orig in a_servers:
                        existing_a = a_servers.pop(orig, None)
                        changed_a = True
                    if existing_a is None:
                        existing_a = a_servers.get(name)
                if want_agy:
                    if not isinstance(a_servers, dict):
                        a_servers = {}
                        agy_data["mcpServers"] = a_servers
                    a_servers[name] = to_agy_entry(cfg, existing_a, disabled=False)
                    changed_a = True
                elif isinstance(a_servers, dict) and name in a_servers:
                    if cfg["transport"] in _AGY_SUPPORTED_TRANSPORTS:
                        a_servers[name] = to_agy_entry(cfg, existing_a, disabled=True)
                    else:
                        a_servers.pop(name, None)
                    changed_a = True
                if changed_a:
                    _write_json_atomic(self.agy_path, agy_data, private=True)

        return self.list_mcp()

    def delete(self, name, targets=None, scope="global", project_path=None):
        name = validate_server_name(name)
        with self._lock:
            if scope == "claude_local":
                if not project_path or not isinstance(project_path, str):
                    raise StoreError("缺少项目路径")
                claude_data, _ce, claude_err = self._load_claude()
                if self.claude_path is None:
                    raise StoreError("未配置 Claude Code 数据目录")
                if claude_err:
                    raise StoreError("无法修改 %s：%s" % (self.claude_path.name, claude_err))
                projects = claude_data.get("projects")
                if not isinstance(projects, dict) or not isinstance(projects.get(project_path), dict):
                    raise StoreError("项目配置不存在", 404)
                pservers = projects[project_path].get("mcpServers")
                if not isinstance(pservers, dict) or name not in pservers:
                    raise StoreError("项目级 MCP 服务器不存在: %s" % name, 404)
                pservers.pop(name, None)
                _write_json_atomic(self.claude_path, claude_data)
                return self.list_mcp()

            chosen = set(targets) if targets is not None else {"claude", "agy", "registry"}
            if not chosen <= {"claude", "agy", "registry"}:
                raise StoreError("非法的删除目标")

            if "claude" in chosen and self.claude_path is not None:
                claude_data, _ce, claude_err = self._load_claude()
                if claude_err:
                    raise StoreError("无法修改 %s：%s" % (self.claude_path.name, claude_err))
                c_servers = claude_data.get("mcpServers")
                if isinstance(c_servers, dict) and name in c_servers:
                    c_servers.pop(name, None)
                    _write_json_atomic(self.claude_path, claude_data)

            if "agy" in chosen and self.agy_path is not None:
                agy_data, _ae, agy_err = self._load_agy()
                if agy_err:
                    raise StoreError("无法修改 %s：%s" % (self.agy_path.name, agy_err))
                a_servers = agy_data.get("mcpServers")
                if isinstance(a_servers, dict) and name in a_servers:
                    a_servers.pop(name, None)
                    _write_json_atomic(self.agy_path, agy_data, private=True)

            if "registry" in chosen:
                reg_servers, _re, reg_err = self._load_registry()
                if not reg_err and name in reg_servers:
                    reg_servers.pop(name, None)
                    self._save_registry(reg_servers)

        return self.list_mcp()

    def promote_local(self, name, project_path, enable_claude=True, enable_agy=False, remove_local=False):
        name = validate_server_name(name)
        if not project_path or not isinstance(project_path, str):
            raise StoreError("缺少项目路径")
        with self._lock:
            claude_data, _ce, claude_err = self._load_claude()
            if self.claude_path is None:
                raise StoreError("未配置 Claude Code 数据目录")
            if claude_err:
                raise StoreError("无法修改 %s：%s" % (self.claude_path.name, claude_err))
            projects = claude_data.get("projects")
            if not isinstance(projects, dict) or not isinstance(projects.get(project_path), dict):
                raise StoreError("项目配置不存在", 404)
            pservers = projects[project_path].get("mcpServers")
            if not isinstance(pservers, dict) or not isinstance(pservers.get(name), dict):
                raise StoreError("项目级 MCP 服务器不存在: %s" % name, 404)
            cfg = normalize_server(pservers[name])

        payload = dict(cfg)
        payload["name"] = name
        payload["targets"] = {
            "claude": bool(enable_claude),
            "agy": bool(enable_agy) and cfg["transport"] in _AGY_SUPPORTED_TRANSPORTS,
        }
        self.save(payload)
        if remove_local:
            self.delete(name, scope="claude_local", project_path=project_path)
        return self.list_mcp()
