"""Configuration, bundle discovery (default ~/.labmemo/), local cache/state paths, and atomic I/O."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import getpass
import hashlib
import json
import os
import random
import re
import shutil
import socket
import stat
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl  # type: ignore[import-not-found]
except ImportError:
    fcntl = None  # type: ignore[assignment]

if os.name == "nt":
    import ctypes
    import msvcrt

RESERVED_PROJECT_NAMES = frozenset({"common", "shared", "root", "-", ".", ".."})
DEFAULT_LOCK_TIMEOUT = 30.0
DEFAULT_LOCK_STALE_SECONDS = 300.0
_HELD_LOCKS_LOCAL = threading.local()


def _held_locks() -> dict[Path, int]:
    held = getattr(_HELD_LOCKS_LOCAL, "held", None)
    if held is None:
        held = {}
        _HELD_LOCKS_LOCAL.held = held
    return held


class ConfigError(RuntimeError):
    """Raised on invalid configuration, lookup failure, or I/O constraint violation."""


def validate_project_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        raise ConfigError("Project name must not be empty")
    if clean.lower() in RESERVED_PROJECT_NAMES:
        raise ConfigError(f"Invalid project name {name!r}: reserved scope name")
    if clean.startswith(".") or ".." in clean or "/" in clean or "\\" in clean or any(ord(c) < 32 for c in clean):
        raise ConfigError(f"Invalid project name {name!r}: must be a single non-hidden directory name")
    return clean


@dataclasses.dataclass(frozen=True)
class ProjectBinding:
    name: str
    bundle: str
    root: Path | None = None
    aliases: tuple[str, ...] = ()

    def matches(self, query: str) -> bool:
        q = query.strip().lower()
        return bool(q) and (self.name.lower() == q or any(a.lower() == q for a in self.aliases))


@dataclasses.dataclass(frozen=True)
class BundleConfig:
    name: str
    path: Path
    readonly: bool = False


@dataclasses.dataclass
class LabmemoConfig:
    bundles: list[BundleConfig] = dataclasses.field(default_factory=list)
    projects: list[ProjectBinding] = dataclasses.field(default_factory=list)
    language: str = "en"
    user: str = ""
    cache_dir: Path = dataclasses.field(default_factory=Path)
    state_dir: Path = dataclasses.field(default_factory=Path)
    config_path: Path = dataclasses.field(default_factory=Path)
    extra_config: dict[str, Any] = dataclasses.field(default_factory=dict, repr=False)
    _discovered_paths: set[Path] = dataclasses.field(default_factory=set, repr=False)
    _raw_user: str = dataclasses.field(default="", repr=False)
    _allow_cwd_discovery: bool = dataclasses.field(default=True, repr=False)

    def register_bundle(self, bundle: BundleConfig) -> None:
        self._discovered_paths.discard(bundle.path)
        if not any(b.path == bundle.path for b in self.bundles):
            self.bundles.append(bundle)

    def resolve_bundle(self, ref: str | None = None, cwd: str | Path | None = None) -> BundleConfig:
        if ref:
            for b in self.bundles:
                if b.name.lower() == ref.strip().lower():
                    return b
            cand = Path(expand(ref)).resolve()
            for b in self.bundles:
                if b.path == cand:
                    return b
            if is_okf_bundle(cand):
                return BundleConfig(name=cand.name.lstrip(".") or "bundle", path=cand)
            raise ConfigError(f"Unknown bundle: {ref!r}")
        if cwd:
            here = Path(expand(str(cwd))).resolve()
            if self._allow_cwd_discovery and (auto := discover_bundle(here)):
                for b in self.bundles:
                    if b.path == auto.path:
                        return b
                return auto
            if proj := self.project_for_path(here):
                for b in self.bundles:
                    if b.name == proj.bundle:
                        return b
        if os.environ.get("LABMEMO_HOME") or os.environ.get("LABMEMO_BUNDLE"):
            def_dir = default_bundle_dir()
            for b in self.bundles:
                if b.path == def_dir:
                    return b
            if is_okf_bundle(def_dir):
                return BundleConfig(name="personal", path=def_dir)
        if self.bundles:
            return self.bundles[0]
        return BundleConfig(name="personal", path=default_bundle_dir())

    def project_for_path(self, target: Path) -> ProjectBinding | None:
        resolved = target.resolve()
        best: tuple[int, ProjectBinding] | None = None
        for p in self.projects:
            if p.root and is_within(resolved, p.root):
                depth = len(p.root.parts)
                if best is None or depth > best[0]:
                    best = (depth, p)
        return best[1] if best else None

    def resolve_project(self, name: str | None = None, cwd: str | Path | None = None) -> tuple[BundleConfig, str]:
        if name:
            clean = name.strip()
            if "/" in clean:
                b_ref, p_name = clean.split("/", 1)
                return self.resolve_bundle(b_ref), validate_project_name(p_name)
            for p in self.projects:
                if p.matches(clean):
                    return self.resolve_bundle(p.bundle), p.name
            clean = validate_project_name(clean)
            for b in self.bundles:
                if (b.path / "projects" / clean).is_dir():
                    return b, clean
            return self.resolve_bundle(None, cwd), clean

        here = Path(expand(str(cwd or os.getcwd()))).resolve()
        if bound := self.project_for_path(here):
            return self.resolve_bundle(bound.bundle), bound.name
        for b in self.bundles:
            pdir = b.path / "projects"
            if is_within(here, pdir) and here != pdir.resolve():
                return b, here.relative_to(pdir.resolve()).parts[0]
        raise ConfigError(
            f"No project specified or matched for {here}; pass a project name or register with `labmemo project add`"
        )


def expand(raw: str) -> str:
    return os.path.expanduser(os.path.expandvars(raw))


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (OSError, ValueError):
        return False


def is_safe_bundle_path(path: Path, bundle_root: Path) -> bool:
    """Return True only if path and its resolved target stay within bundle_root."""
    try:
        path.resolve().relative_to(bundle_root.resolve())
        return True
    except (OSError, ValueError):
        return False


def ensure_safe_bundle_path(path: Path, bundle_root: Path, *, label: str = "path") -> Path:
    """Validate that path (and every existing intermediate component) resolves inside bundle_root."""
    root_res = bundle_root.resolve()
    if not is_safe_bundle_path(path, root_res):
        raise ConfigError(f"Refused to access {label} outside bundle root: {path}")
    try:
        rel_parts = path.relative_to(bundle_root).parts
    except ValueError:
        try:
            rel_parts = path.resolve().relative_to(root_res).parts
        except ValueError as exc:
            raise ConfigError(f"Refused to access {label} outside bundle root: {path}") from exc
    cur = bundle_root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink() and not is_safe_bundle_path(cur, root_res):
            raise ConfigError(f"Refused to traverse symlink outside bundle root ({label}): {cur}")
    return path


def is_okf_bundle(directory: Path) -> bool:
    idx = directory / "index.md"
    if not idx.is_file():
        return False
    try:
        head = idx.read_text(encoding="utf-8", errors="ignore")[:512]
    except OSError:
        return False
    return (head.startswith("---\n") or head.startswith("---\r\n")) and "okf_version" in head


def _user_home_dirs() -> set[Path]:
    homes: set[Path] = set()
    try:
        homes.add(Path.home().resolve())
    except OSError:
        pass
    if hasattr(os, "getuid"):
        try:
            import pwd

            pw_dir = pwd.getpwuid(os.getuid()).pw_dir
            if pw_dir:
                homes.add(Path(pw_dir).resolve())
        except Exception:
            pass
    elif os.name == "nt":
        hd = os.environ.get("HOMEDRIVE", "").strip()
        hp = os.environ.get("HOMEPATH", "").strip()
        if hd and hp:
            try:
                homes.add(Path(hd + hp).resolve())
            except OSError:
                pass
    return homes


def discover_bundle(start: Path) -> BundleConfig | None:
    cur = start.resolve()
    homes = _user_home_dirs()
    for cand in (cur, *cur.parents):
        if is_okf_bundle(cand):
            return BundleConfig(name=cand.name.lstrip(".") or "bundle", path=cand.resolve())
        if cand in homes:
            break
        dot = cand / ".labmemo"
        if is_okf_bundle(dot):
            return BundleConfig(name=cand.name or "bundle", path=dot.resolve())
    return None


def default_bundle_dir() -> Path:
    for var in ("LABMEMO_HOME", "LABMEMO_BUNDLE"):
        val = os.environ.get(var, "").strip()
        if val:
            return Path(expand(val)).resolve()
    return (Path.home() / ".labmemo").resolve()


def default_config_path() -> Path:
    if env_cfg := os.environ.get("LABMEMO_CONFIG", "").strip():
        return Path(expand(env_cfg)).resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(expand(xdg)) if xdg else Path.home() / ".config"
    return (base / "labmemo" / "config.json").resolve()


def default_cache_dir(raw: str = "") -> Path:
    if env_dir := os.environ.get("LABMEMO_CACHE_DIR", "").strip():
        return Path(expand(env_dir)).resolve()
    if raw:
        return Path(expand(raw)).resolve()
    if hasattr(os, "getuid"):
        uid = str(os.getuid())
    else:
        uid = re.sub(r"[^A-Za-z0-9_.-]+", "_", default_user()).strip("._") or "user"
    return (Path(tempfile.gettempdir()) / f"labmemo-okf-{uid}").resolve()


def default_state_dir(raw: str = "") -> Path:
    if env_dir := os.environ.get("LABMEMO_STATE_DIR", "").strip():
        return Path(expand(env_dir)).resolve()
    if raw:
        return Path(expand(raw)).resolve()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(expand(xdg)) if xdg else Path.home() / ".local" / "state"
    return (base / "labmemo").resolve()


def default_user(raw: str = "") -> str:
    if env_u := os.environ.get("LABMEMO_USER", "").strip():
        return env_u
    if raw.strip():
        return raw.strip()
    try:
        return getpass.getuser()
    except Exception:
        return "user"


def _unique_bundle_name(base: str, seen_names: set[str]) -> str:
    clean = (base or "bundle").strip() or "bundle"
    if clean.lower() not in seen_names:
        seen_names.add(clean.lower())
        return clean
    i = 2
    while f"{clean}-{i}".lower() in seen_names:
        i += 1
    cand = f"{clean}-{i}"
    seen_names.add(cand.lower())
    return cand


def load_config(
    config_path: str | Path | None = None,
    cwd: str | Path | None = None,
    *,
    discover_cwd: bool = True,
) -> LabmemoConfig:
    cfg_path = Path(expand(str(config_path))).resolve() if config_path else default_config_path()
    data: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Failed to read config {cfg_path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"Config {cfg_path} must be a JSON object")
        data = loaded

    bundles: list[BundleConfig] = []
    seen_paths: set[Path] = set()
    seen_names: set[str] = set()
    discovered_paths: set[Path] = set()
    raw_bundles = data.get("bundles", [])
    if not isinstance(raw_bundles, list):
        raise ConfigError(f"Config {cfg_path}: 'bundles' must be a JSON array")
    for entry in raw_bundles:
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        bpath = Path(expand(str(entry["path"]))).resolve()
        if bpath in seen_paths:
            continue
        raw_name = str(entry.get("name") or bpath.name.lstrip(".") or "bundle").strip()
        name = _unique_bundle_name(raw_name, seen_names)
        bundles.append(BundleConfig(name=name, path=bpath, readonly=bool(entry.get("readonly", False))))
        seen_paths.add(bpath)

    configured_default_bname = bundles[0].name if bundles else ""
    if cwd and discover_cwd:
        auto = discover_bundle(Path(expand(str(cwd))).resolve())
        if auto and auto.path not in seen_paths:
            auto_name = _unique_bundle_name(auto.name, seen_names)
            bundles.insert(0, BundleConfig(name=auto_name, path=auto.path, readonly=auto.readonly))
            seen_paths.add(auto.path)
            discovered_paths.add(auto.path)
    def_dir = default_bundle_dir()
    if def_dir not in seen_paths and is_okf_bundle(def_dir):
        if not bundles or os.environ.get("LABMEMO_HOME") or os.environ.get("LABMEMO_BUNDLE"):
            def_name = _unique_bundle_name("personal", seen_names)
            bundles.insert(0, BundleConfig(name=def_name, path=def_dir))
            seen_paths.add(def_dir)
            discovered_paths.add(def_dir)

    projects: list[ProjectBinding] = []
    default_bname = configured_default_bname or (bundles[0].name if bundles else "personal")
    raw_projects = data.get("projects", [])
    if not isinstance(raw_projects, list):
        raise ConfigError(f"Config {cfg_path}: 'projects' must be a JSON array")
    for entry in raw_projects:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        root_raw = entry.get("root") or entry.get("path")
        root = Path(expand(str(root_raw))).resolve() if root_raw else None
        aliases = tuple(str(a).strip() for a in (entry.get("aliases") or []) if str(a).strip())
        projects.append(
            ProjectBinding(
                name=str(entry["name"]).strip(),
                bundle=str(entry.get("bundle") or default_bname).strip(),
                root=root,
                aliases=aliases,
            )
        )

    raw_user = str(data.get("user", "")).strip()
    extra = {k: v for k, v in data.items() if k not in ("language", "user", "bundles", "projects")}
    return LabmemoConfig(
        bundles=bundles,
        projects=projects,
        language=str(data.get("language", "en")).strip() or "en",
        user=default_user(raw_user),
        cache_dir=default_cache_dir(str(data.get("cache_dir", ""))),
        state_dir=default_state_dir(str(data.get("state_dir", ""))),
        config_path=cfg_path,
        extra_config=extra,
        _discovered_paths=discovered_paths,
        _raw_user=raw_user,
        _allow_cwd_discovery=discover_cwd,
    )


def save_config(cfg: LabmemoConfig) -> Path:
    env_user = os.environ.get("LABMEMO_USER", "").strip()
    saved_user = cfg._raw_user if (cfg._raw_user and env_user and cfg.user == env_user) else cfg.user
    persisted_bundles = [b for b in cfg.bundles if b.path not in cfg._discovered_paths]
    data: dict[str, Any] = dict(cfg.extra_config)
    data.update(
        {
            "language": cfg.language,
            "user": saved_user,
            "bundles": [
                {"name": b.name, "path": str(b.path), **({"readonly": True} if b.readonly else {})}
                for b in persisted_bundles
            ],
            "projects": [
                {
                    "name": p.name,
                    "bundle": p.bundle,
                    **({"root": str(p.root)} if p.root else {}),
                    **({"aliases": list(p.aliases)} if p.aliases else {}),
                }
                for p in cfg.projects
            ],
        }
    )
    atomic_write(cfg.config_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", private=True)
    return cfg.config_path


def ensure_private_dir(path: Path) -> Path:
    raw = Path(os.path.abspath(os.fspath(path)))
    if raw.is_symlink():
        raise ConfigError(f"Refusing symlinked private directory: {raw}")
    if not raw.exists():
        raw.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        st = os.lstat(raw)
    except OSError as exc:
        raise ConfigError(f"Cannot stat private directory {raw}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ConfigError(f"Private directory path is not a regular directory: {raw}")
    if os.name != "nt":
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise ConfigError(
                f"Private directory {raw} is owned by uid {st.st_uid}, expected {os.getuid()}; "
                "set LABMEMO_CACHE_DIR or LABMEMO_STATE_DIR to a user-owned path."
            )
        if stat.S_IMODE(st.st_mode) & 0o077:
            try:
                os.chmod(raw, 0o700)
                st_after = os.lstat(raw)
            except OSError as exc:
                raise ConfigError(f"Failed to enforce 0700 permissions on private directory {raw}: {exc}") from exc
            if stat.S_ISLNK(st_after.st_mode) or (stat.S_IMODE(st_after.st_mode) & 0o077):
                raise ConfigError(
                    f"Private directory {raw} remained group/world-accessible ({oct(stat.S_IMODE(st_after.st_mode))})"
                )
    return raw


def _default_file_mode() -> int:
    if os.name == "nt":
        return 0o666
    cur = os.umask(0)
    os.umask(cur)
    return 0o666 & ~cur


def _replace_with_retry(src: str | Path, dst: str | Path) -> None:
    if os.name != "nt":
        os.replace(src, dst)
        return
    delay = 0.01
    for attempt in range(20):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(delay)
            delay = min(delay * 1.5, 0.08)


def _rename_with_retry(src: str | Path, dst: str | Path) -> None:
    if os.name != "nt":
        os.rename(src, dst)
        return
    delay = 0.01
    for attempt in range(10):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(delay)
            delay = min(delay * 1.5, 0.08)


def atomic_write(path: Path, text: str, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    if not private and os.name != "nt":
        with contextlib.suppress(OSError):
            existing_mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            mode = 0o600 if private else (existing_mode if existing_mode is not None else _default_file_mode())
            with contextlib.suppress(OSError):
                os.chmod(tmp_name, mode)
        _replace_with_retry(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _default_dir_mode() -> int:
    if os.name == "nt":
        return 0o777
    cur = os.umask(0)
    os.umask(cur)
    return 0o777 & ~cur


def _env_float(name: str, default: float, *, minimum: float = 0.05) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return max(minimum, val)


def acquire_flock(fd: int, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> bool:
    """Acquire an exclusive file lock with bounded retries on both POSIX and Windows."""
    deadline = time.monotonic() + max(0.0, timeout)
    delay = 0.01
    if os.name == "nt":
        try:
            if os.fstat(fd).st_size == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\0")
        except OSError:
            pass
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            retryable = (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK)
            if hasattr(errno, "EDEADLK"):
                retryable = (*retryable, errno.EDEADLK)
            if exc.errno not in retryable and not isinstance(exc, PermissionError):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(delay, remaining) * (0.8 + 0.4 * random.random()))
            delay = min(delay * 1.5, 0.1)


def release_flock(fd: int) -> None:
    """Release an exclusive file lock acquired by acquire_flock."""
    if fcntl is not None:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
    elif os.name == "nt":
        with contextlib.suppress(OSError):
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == ERROR_ACCESS_DENIED
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_lock_owner(lock_dir: Path) -> dict[str, Any] | None:
    owner_path = lock_dir / "owner.json"
    try:
        data = json.loads(owner_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        return None
    return None


def _write_lock_owner(lock_dir: Path, payload: dict[str, Any]) -> None:
    owner_path = lock_dir / "owner.json"
    tmp_path = lock_dir / f".owner-{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp"
    text = json.dumps(payload, ensure_ascii=False) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, _default_file_mode())
        _replace_with_retry(tmp_path, owner_path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _lock_snapshot(lock_dir: Path) -> tuple[int, int, str] | None:
    try:
        st = lock_dir.stat()
    except OSError:
        return None
    owner = _read_lock_owner(lock_dir)
    token = str(owner.get("token") or "") if owner is not None else ""
    return (st.st_ino, st.st_mtime_ns, token)


def _is_stale_lock_dir(
    lock_dir: Path, *, my_host: str, stale_seconds: float
) -> tuple[bool, str, tuple[int, int, str] | None]:
    try:
        st = lock_dir.stat()
    except FileNotFoundError:
        return False, "released", None
    except OSError as exc:
        return False, f"stat error: {exc}", None
    age = max(0.0, time.time() - st.st_mtime)
    owner = _read_lock_owner(lock_dir)
    token = str(owner.get("token") or "") if owner is not None else ""
    snap = (st.st_ino, st.st_mtime_ns, token)
    if owner is not None:
        host = str(owner.get("host") or "")
        pid = owner.get("pid")
        desc = f"host={host or '?'} pid={pid} age={age:.1f}s"
        if host and host == my_host and isinstance(pid, int):
            if _pid_alive(pid):
                return False, desc, snap
            if age >= min(1.0, stale_seconds):
                return True, f"dead owner ({desc})", snap
            return False, desc, snap
        if age >= stale_seconds:
            return True, f"expired owner ({desc})", snap
        return False, desc, snap
    try:
        for entry in lock_dir.iterdir():
            name = entry.name
            if name.startswith(".owner-") and name.endswith(".tmp"):
                parts = name[7:-4].split("-", 1)
                if parts and parts[0].isdigit() and _pid_alive(int(parts[0])) and age < stale_seconds:
                    return False, f"initializing lock dir pid={parts[0]} age={age:.1f}s", snap
    except OSError:
        pass
    if age >= min(5.0, stale_seconds):
        return True, f"incomplete lock dir age={age:.1f}s", snap
    return False, f"initializing lock dir age={age:.1f}s", snap


def _reap_lock_dir(
    lock_dir: Path,
    expected_snapshot: tuple[int, int, str] | None = None,
    *,
    my_host: str = "",
    stale_seconds: float = DEFAULT_LOCK_STALE_SECONDS,
) -> bool:
    """Safely reap a stale lock directory using a short reap guard and re-verification."""
    if expected_snapshot is None:
        reap_path = lock_dir.parent / f".tmp-lock-reap-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            _rename_with_retry(lock_dir, reap_path)
        except OSError:
            return False
        shutil.rmtree(reap_path, ignore_errors=True)
        return True

    reap_guard = lock_dir.parent / f".{lock_dir.name.lstrip('.')}.reap.d"
    try:
        os.mkdir(reap_guard)
    except FileExistsError:
        with contextlib.suppress(OSError):
            if time.time() - reap_guard.stat().st_mtime >= 10.0:
                stale_guard = lock_dir.parent / f".tmp-reap-guard-{os.getpid()}-{uuid.uuid4().hex[:8]}"
                os.rename(reap_guard, stale_guard)
                shutil.rmtree(stale_guard, ignore_errors=True)
        return False
    except OSError:
        return False

    try:
        stale_now, _, current_snap = _is_stale_lock_dir(lock_dir, my_host=my_host, stale_seconds=stale_seconds)
        if not stale_now or current_snap != expected_snapshot:
            return False
        reap_path = lock_dir.parent / f".tmp-lock-reap-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            _rename_with_retry(lock_dir, reap_path)
        except OSError:
            return False
        shutil.rmtree(reap_path, ignore_errors=True)
        return True
    finally:
        with contextlib.suppress(OSError):
            reap_guard.rmdir()


def _release_lock_dir(lock_dir: Path, token: str) -> None:
    owner = _read_lock_owner(lock_dir)
    if owner is not None and owner.get("token") != token:
        return
    with contextlib.suppress(OSError):
        (lock_dir / "owner.json").unlink()
    for attempt in range(4):
        try:
            lock_dir.rmdir()
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt < 3:
                time.sleep(0.005 * (attempt + 1))
    owner_after = _read_lock_owner(lock_dir)
    if owner_after is None or owner_after.get("token") == token:
        _reap_lock_dir(lock_dir)


def _parent_allows_mkdir(parent_dir: Path) -> bool:
    """Distinguish an unwritable parent directory from transient Windows delete-pending contention on lock_dir."""
    probe = parent_dir / f".lock-probe-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        os.mkdir(probe)
    except PermissionError:
        return False
    except OSError:
        return True
    with contextlib.suppress(OSError):
        os.rmdir(probe)
    return True


@contextlib.contextmanager
def _locked_dir(
    lock_dir: Path,
    *,
    lock_key: Path,
    fallback_prefix: str = "bundle-lock",
    timeout: float | None = None,
    stale_seconds: float | None = None,
    private_dir: bool = False,
) -> Iterator[None]:
    """Acquire an NFS-safe atomic mkdir lock with bounded wait and race-safe stale-lock recovery."""
    held = _held_locks()
    if held.get(lock_key, 0) > 0:
        held[lock_key] += 1
        try:
            yield
        finally:
            held[lock_key] -= 1
        return

    eff_timeout = _env_float("LABMEMO_LOCK_TIMEOUT", DEFAULT_LOCK_TIMEOUT) if timeout is None else max(0.0, timeout)
    eff_stale = (
        _env_float("LABMEMO_LOCK_STALE_SECONDS", DEFAULT_LOCK_STALE_SECONDS)
        if stale_seconds is None
        else max(0.05, stale_seconds)
    )
    if private_dir:
        ensure_private_dir(lock_dir.parent)
    else:
        lock_dir.parent.mkdir(parents=True, exist_ok=True)
    my_host = socket.gethostname()
    token = uuid.uuid4().hex
    deadline = time.monotonic() + eff_timeout
    delay = 0.02
    used_fallback = False
    last_holder = "unknown"

    while True:
        try:
            os.mkdir(lock_dir)
        except PermissionError:
            if not _parent_allows_mkdir(lock_dir.parent):
                if used_fallback:
                    raise
                used_fallback = True
                fallback_dir = ensure_private_dir(default_cache_dir())
                digest = hashlib.sha256(str(lock_key).encode("utf-8")).hexdigest()[:12]
                lock_dir = fallback_dir / f"{fallback_prefix}-{digest}.lock.d"
                continue
            stale, holder_desc, snap = _is_stale_lock_dir(lock_dir, my_host=my_host, stale_seconds=eff_stale)
            if stale and _reap_lock_dir(lock_dir, snap, my_host=my_host, stale_seconds=eff_stale):
                continue
            last_holder = f"transient lock contention ({holder_desc})"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConfigError(
                    f"Timed out after {eff_timeout:.1f}s waiting for lock {lock_dir} ({last_holder})"
                )
            time.sleep(min(delay, remaining) * (0.8 + 0.4 * random.random()))
            delay = min(delay * 1.5, 0.2)
            continue
        except FileExistsError:
            stale, last_holder, snap = _is_stale_lock_dir(lock_dir, my_host=my_host, stale_seconds=eff_stale)
            if stale and _reap_lock_dir(lock_dir, snap, my_host=my_host, stale_seconds=eff_stale):
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConfigError(
                    f"Timed out after {eff_timeout:.1f}s waiting for lock {lock_dir} ({last_holder})"
                )
            time.sleep(min(delay, remaining) * (0.8 + 0.4 * random.random()))
            delay = min(delay * 1.5, 0.2)
            continue

        my_ino: int | None = None
        try:
            with contextlib.suppress(OSError):
                my_ino = lock_dir.stat().st_ino
            if os.name != "nt":
                with contextlib.suppress(OSError):
                    os.chmod(lock_dir, 0o700 if private_dir else _default_dir_mode())
            _write_lock_owner(
                lock_dir,
                {"host": my_host, "pid": os.getpid(), "token": token, "acquired_at": time.time()},
            )
            cur_owner = _read_lock_owner(lock_dir)
            if cur_owner is None or cur_owner.get("token") != token:
                if time.monotonic() < deadline:
                    time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                    continue
                raise ConfigError(f"Lock directory {lock_dir} was replaced during initialization")
            break
        except FileNotFoundError:
            if time.monotonic() < deadline:
                time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                continue
            raise ConfigError(f"Timed out after {eff_timeout:.1f}s initializing lock {lock_dir}")
        except Exception:
            try:
                cur_st = lock_dir.stat()
                cur_owner = _read_lock_owner(lock_dir)
                same_dir = my_ino is None or cur_st.st_ino == my_ino
                if same_dir and (cur_owner is None or cur_owner.get("token") == token):
                    with contextlib.suppress(OSError):
                        (lock_dir / "owner.json").unlink()
                    with contextlib.suppress(OSError):
                        lock_dir.rmdir()
            except OSError:
                pass
            raise

    held[lock_key] = 1
    try:
        yield
    finally:
        held.pop(lock_key, None)
        _release_lock_dir(lock_dir, token)


@contextlib.contextmanager
def locked_bundle(
    bundle_root: Path,
    *,
    timeout: float | None = None,
    stale_seconds: float | None = None,
) -> Iterator[None]:
    """Acquire an NFS-safe atomic mkdir lock with bounded wait and stale-lock recovery."""
    key = bundle_root.resolve()
    with _locked_dir(
        bundle_root / ".labmemo.lock.d",
        lock_key=key,
        fallback_prefix="bundle-lock",
        timeout=timeout,
        stale_seconds=stale_seconds,
        private_dir=False,
    ):
        yield


@contextlib.contextmanager
def locked_config(
    config_path: str | Path | None = None,
    *,
    timeout: float | None = None,
    stale_seconds: float | None = None,
) -> Iterator[None]:
    """Serialize read-modify-write updates to config.json across concurrent sessions."""
    cfg_path = Path(expand(str(config_path))).resolve() if config_path else default_config_path().resolve()
    lock_dir = cfg_path.parent / f".{cfg_path.name}.lock.d"
    with _locked_dir(
        lock_dir,
        lock_key=lock_dir,
        fallback_prefix="config-lock",
        timeout=timeout,
        stale_seconds=stale_seconds,
        private_dir=True,
    ):
        yield
