"""Cross-CLI Agent Skills scanner, registry, and synchronizer (Claude Code & AGY)."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
from pathlib import Path

from .store import StoreError, _iso_from_mtime, path_size, remove_path

_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_FM_RE = re.compile(r"^\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)


def _is_link_or_junction(p):
    if p.is_symlink():
        return True
    fn = getattr(p, "is_junction", None)
    if callable(fn):
        try:
            return bool(fn())
        except OSError:
            return False
    return False


def _remove_skill_dir(p):
    """Remove a skill directory safely without following symlinks or junctions."""
    if not p.exists() and not _is_link_or_junction(p):
        return
    if _is_link_or_junction(p):
        try:
            p.unlink()
        except OSError:
            # Windows junctions are removed with rmdir(), never rmtree().
            p.rmdir()
        return
    remove_path(p)


def _copy_skill_dir(src, dst):
    """Copy a skill directory atomically to *dst*, dereferencing symlinks."""
    if not src.is_dir():
        raise StoreError("源 Skill 目录不存在")
    if src.resolve() == dst.resolve():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / (dst.name + ".cm-tmp")
    _remove_skill_dir(tmp)
    try:
        shutil.copytree(str(src), str(tmp), symlinks=False)
        _remove_skill_dir(dst)
        os.replace(str(tmp), str(dst))
    except Exception:
        _remove_skill_dir(tmp)
        raise


def _write_skill_md(skill_dir, content):
    skill_dir.mkdir(parents=True, exist_ok=True)
    path = skill_dir / "SKILL.md"
    tmp = path.with_name(path.name + ".cm-tmp")
    tmp.write_bytes(content.encode("utf-8"))
    os.replace(str(tmp), str(path))


def _unquote_yaml_scalar(val):
    val = val.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


def parse_frontmatter(text):
    """Extract ``name``, ``description``, and ``allowed_tools`` from SKILL.md YAML frontmatter."""
    out = {"name": None, "description": None, "allowed_tools": None}
    m = _FM_RE.match(text or "")
    if not m:
        return out
    lines = m.group(1).splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        km = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not km:
            i += 1
            continue
        key = km.group(1).lower()
        val = km.group(2).strip()
        if val in (">", ">-", ">+", "|", "|-", "|+"):
            block_lines = []
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if nxt.startswith((" ", "\t")) or not nxt.strip():
                    block_lines.append(nxt.strip())
                    i += 1
                else:
                    break
            if val.startswith(">"):
                parsed = " ".join(s for s in block_lines if s).strip()
            else:
                parsed = "\n".join(block_lines).strip()
        else:
            parsed = _unquote_yaml_scalar(val)
            i += 1
        if key == "name" and parsed:
            out["name"] = parsed
        elif key == "description" and parsed:
            out["description"] = parsed
        elif key == "allowed-tools" and parsed:
            out["allowed_tools"] = parsed
    return out


def validate_skill_name(name):
    if not isinstance(name, str) or not _SKILL_NAME_RE.match(name.strip()):
        raise StoreError("Skill 名称不合法（仅允许字母、数字、下划线、点或连字符，且不能以符号开头）")
    return name.strip()


def _dir_signature(skill_dir):
    """Compute a stable content digest of a skill directory (normalizing SKILL.md newlines)."""
    h = hashlib.sha256()
    if not skill_dir.is_dir():
        return ""
    entries = []
    for root, dirs, files in os.walk(skill_dir, followlinks=True):
        dirs.sort()
        files.sort()
        for f in files:
            if f.endswith(".cm-tmp"):
                continue
            p = Path(root) / f
            rel = p.relative_to(skill_dir).as_posix()
            entries.append((rel, p))
    entries.sort(key=lambda item: item[0])
    for rel, p in entries:
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        if rel == "SKILL.md":
            raw = raw.replace(b"\r\n", b"\n")
        h.update(raw)
        h.update(b"\x00")
    return h.hexdigest()


def _inspect_skill_dir(skill_dir):
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    try:
        text = skill_md.read_bytes().decode("utf-8-sig", "replace")
        st = skill_md.stat()
    except OSError:
        return None
    fm = parse_frontmatter(text)
    extra = []
    for root, dirs, files in os.walk(skill_dir, followlinks=True):
        dirs.sort()
        files.sort()
        for f in files:
            if f.endswith(".cm-tmp"):
                continue
            p = Path(root) / f
            rel = p.relative_to(skill_dir).as_posix()
            if rel != "SKILL.md":
                extra.append(rel)
    return {
        "dir": skill_dir,
        "frontmatter": fm,
        "extra_files": extra,
        "size": path_size(skill_dir),
        "mtime": _iso_from_mtime(st.st_mtime),
        "is_symlink": _is_link_or_junction(skill_dir),
        "digest": _dir_signature(skill_dir),
    }


def _scan_skills_root(skills_dir):
    found = {}
    if skills_dir is None or not skills_dir.is_dir():
        return found
    for d in sorted(skills_dir.iterdir()):
        if not d.is_dir() or not _SKILL_NAME_RE.match(d.name):
            continue
        info = _inspect_skill_dir(d)
        if info is not None:
            found[d.name] = info
    return found


class SkillManager:
    """Unified Agent Skills manager spanning Claude Code and AGY."""

    def __init__(self, claude_store=None, agy_store=None, data_dir=None):
        self.claude_store = claude_store
        self.agy_store = agy_store
        base_data = data_dir or (
            claude_store.data_dir if claude_store is not None
            else (agy_store.data_dir if agy_store is not None else Path.home() / ".fishai-manager")
        )
        self.data_dir = Path(base_data).expanduser().resolve()
        self.registry_dir = self.data_dir / "skills-registry"
        self._lock = threading.RLock()

    @property
    def claude_skills_dir(self):
        return self.claude_store.skills_dir if self.claude_store is not None else None

    @property
    def agy_skills_dir(self):
        return self.agy_store.skills_dir if self.agy_store is not None else None

    @property
    def agents_skills_dir(self):
        if self.agy_store is None:
            return None
        extras = self.agy_store.extra_skills_dirs
        return extras[0] if extras else None

    def _scan_all(self):
        claude_map = _scan_skills_root(self.claude_skills_dir)
        agy_cfg_map = _scan_skills_root(self.agy_skills_dir)
        agents_map = _scan_skills_root(self.agents_skills_dir)
        reg_map = _scan_skills_root(self.registry_dir)
        return claude_map, agy_cfg_map, agents_map, reg_map

    def list_skills(self):
        with self._lock:
            claude_map, agy_cfg_map, agents_map, reg_map = self._scan_all()
            names = sorted(set(claude_map) | set(agy_cfg_map) | set(agents_map) | set(reg_map))
            items = []
            for name in names:
                c = claude_map.get(name)
                ac = agy_cfg_map.get(name)
                ag = agents_map.get(name)
                r = reg_map.get(name)
                agy_eff = ac or ag
                primary = c or agy_eff or r
                if primary is None:
                    continue
                conflict = bool(c is not None and agy_eff is not None and c["digest"] != agy_eff["digest"])
                fm = primary["frontmatter"]
                items.append({
                    "name": name,
                    "title": fm.get("name") or name,
                    "description": fm.get("description") or "",
                    "allowed_tools": fm.get("allowed_tools"),
                    "extra_files": primary["extra_files"],
                    "size": primary["size"],
                    "mtime": primary["mtime"],
                    "conflict": conflict,
                    "in_registry": r is not None,
                    "targets": {
                        "claude": {
                            "available": self.claude_skills_dir is not None,
                            "present": c is not None,
                            "enabled": c is not None,
                            "is_symlink": bool(c and c["is_symlink"]),
                        },
                        "agy": {
                            "available": self.agy_skills_dir is not None,
                            "present": agy_eff is not None,
                            "enabled": agy_eff is not None,
                            "in_config": ac is not None,
                            "in_agents": ag is not None,
                            "is_symlink": bool(agy_eff and agy_eff["is_symlink"]),
                        },
                    },
                })
            return {
                "skills": items,
                "paths": {
                    "claude": str(self.claude_skills_dir) if self.claude_skills_dir else None,
                    "agy": str(self.agy_skills_dir) if self.agy_skills_dir else None,
                    "agents": str(self.agents_skills_dir) if self.agents_skills_dir else None,
                    "registry": str(self.registry_dir),
                },
                "exists": {
                    "claude": bool(self.claude_skills_dir and self.claude_skills_dir.is_dir()),
                    "agy": bool(self.agy_skills_dir and self.agy_skills_dir.is_dir()),
                    "agents": bool(self.agents_skills_dir and self.agents_skills_dir.is_dir()),
                },
            }

    def get_skill(self, name):
        name = validate_skill_name(name)
        with self._lock:
            claude_map, agy_cfg_map, agents_map, reg_map = self._scan_all()
            c = claude_map.get(name)
            ac = agy_cfg_map.get(name)
            ag = agents_map.get(name)
            r = reg_map.get(name)
            agy_eff = ac or ag
            primary = c or agy_eff or r
            if primary is None:
                raise StoreError("Skill 不存在: %s" % name, 404)
            content = (primary["dir"] / "SKILL.md").read_bytes().decode("utf-8-sig", "replace")
            conflict = bool(c is not None and agy_eff is not None and c["digest"] != agy_eff["digest"])
            return {
                "name": name,
                "content": content,
                "frontmatter": primary["frontmatter"],
                "extra_files": primary["extra_files"],
                "size": primary["size"],
                "mtime": primary["mtime"],
                "conflict": conflict,
                "in_registry": r is not None,
                "targets": {
                    "claude": {"present": c is not None, "enabled": c is not None},
                    "agy": {
                        "present": agy_eff is not None,
                        "enabled": agy_eff is not None,
                        "in_config": ac is not None,
                        "in_agents": ag is not None,
                    },
                },
            }

    def toggle(self, name, target, enabled):
        name = validate_skill_name(name)
        if target not in ("claude", "agy"):
            raise StoreError("未知的目标 CLI: %s" % target)
        if not isinstance(enabled, bool):
            raise StoreError("enabled 必须是布尔值")

        with self._lock:
            claude_map, agy_cfg_map, agents_map, reg_map = self._scan_all()
            c = claude_map.get(name)
            ac = agy_cfg_map.get(name)
            ag = agents_map.get(name)
            r = reg_map.get(name)

            # Resolve best source directory for snapshotting / enabling.
            if target == "claude":
                src_info = c or ac or ag or r
            else:
                src_info = ac or ag or c or r

            if src_info is None:
                raise StoreError("Skill 不存在: %s" % name, 404)

            # Always snapshot into registry before mutating so toggling off never loses files.
            reg_dst = self.registry_dir / name
            if src_info["dir"] != reg_dst:
                _copy_skill_dir(src_info["dir"], reg_dst)

            if target == "claude":
                if self.claude_skills_dir is None:
                    raise StoreError("未配置 Claude Code 数据目录")
                dst = self.claude_skills_dir / name
                if enabled:
                    _copy_skill_dir(reg_dst, dst)
                else:
                    _remove_skill_dir(dst)
            else:
                if self.agy_skills_dir is None:
                    raise StoreError("未配置 AGY 数据目录")
                dst = self.agy_skills_dir / name
                if enabled:
                    _copy_skill_dir(reg_dst, dst)
                else:
                    _remove_skill_dir(dst)
                    if self.agents_skills_dir is not None:
                        _remove_skill_dir(self.agents_skills_dir / name)

        return self.list_skills()

    def save(self, payload):
        if not isinstance(payload, dict):
            raise StoreError("请求体必须是对象")
        name = validate_skill_name(payload.get("name"))
        orig = payload.get("original_name")
        orig = validate_skill_name(orig) if orig else None
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise StoreError("SKILL.md 内容不能为空")
        targets = payload.get("targets") or {}
        if not isinstance(targets, dict):
            raise StoreError("targets 必须是对象")
        want_claude = bool(targets.get("claude"))
        want_agy = bool(targets.get("agy"))

        with self._lock:
            claude_map, agy_cfg_map, agents_map, reg_map = self._scan_all()
            reg_dst = self.registry_dir / name

            # Preserve existing auxiliary files (scripts/, references/, etc.) on edit or rename.
            lookup = orig or name
            existing = (
                claude_map.get(lookup)
                or agy_cfg_map.get(lookup)
                or agents_map.get(lookup)
                or reg_map.get(lookup)
            )
            if existing is not None and existing["dir"] != reg_dst:
                _copy_skill_dir(existing["dir"], reg_dst)

            _write_skill_md(reg_dst, content)

            # Remove old directory locations if renamed.
            if orig and orig != name:
                _remove_skill_dir(self.registry_dir / orig)
                if self.claude_skills_dir is not None:
                    _remove_skill_dir(self.claude_skills_dir / orig)
                if self.agy_skills_dir is not None:
                    _remove_skill_dir(self.agy_skills_dir / orig)
                if self.agents_skills_dir is not None:
                    _remove_skill_dir(self.agents_skills_dir / orig)

            # Sync to Claude Code
            if self.claude_skills_dir is not None:
                c_dst = self.claude_skills_dir / name
                if want_claude:
                    _copy_skill_dir(reg_dst, c_dst)
                else:
                    _remove_skill_dir(c_dst)

            # Sync to AGY
            if self.agy_skills_dir is not None:
                a_dst = self.agy_skills_dir / name
                if want_agy:
                    _copy_skill_dir(reg_dst, a_dst)
                    # If an older copy also lives in ~/.agents/skills, keep it in sync or remove duplicate.
                    if self.agents_skills_dir is not None and (self.agents_skills_dir / name).exists():
                        _copy_skill_dir(reg_dst, self.agents_skills_dir / name)
                else:
                    _remove_skill_dir(a_dst)
                    if self.agents_skills_dir is not None:
                        _remove_skill_dir(self.agents_skills_dir / name)

        return self.list_skills()

    def delete(self, name, targets=None):
        name = validate_skill_name(name)
        chosen = set(targets) if targets is not None else {"claude", "agy", "agents", "registry"}
        if not chosen <= {"claude", "agy", "agents", "registry"}:
            raise StoreError("非法的删除目标")

        with self._lock:
            if "claude" in chosen and self.claude_skills_dir is not None:
                _remove_skill_dir(self.claude_skills_dir / name)
            if "agy" in chosen and self.agy_skills_dir is not None:
                _remove_skill_dir(self.agy_skills_dir / name)
            if "agents" in chosen and self.agents_skills_dir is not None:
                _remove_skill_dir(self.agents_skills_dir / name)
            if "registry" in chosen:
                _remove_skill_dir(self.registry_dir / name)

        return self.list_skills()
