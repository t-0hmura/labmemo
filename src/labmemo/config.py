"""Configuration, bundle discovery (default ~/.labmemo/), local cache/state paths, and atomic I/O."""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import getpass
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Iterator

RESERVED_PROJECT_NAMES = frozenset({"common", "shared", "root", "-", ".", ".."})
_HELD_LOCKS: dict[Path, int] = {}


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
            if auto := discover_bundle(here):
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


def is_okf_bundle(directory: Path) -> bool:
    idx = directory / "index.md"
    if not idx.is_file():
        return False
    try:
        head = idx.read_text(encoding="utf-8", errors="ignore")[:512]
    except OSError:
        return False
    return (head.startswith("---\n") or head.startswith("---\r\n")) and "okf_version" in head


def discover_bundle(start: Path) -> BundleConfig | None:
    cur = start.resolve()
    for cand in (cur, *cur.parents):
        if is_okf_bundle(cand):
            return BundleConfig(name=cand.name.lstrip(".") or "bundle", path=cand.resolve())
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
    uid = os.getuid() if hasattr(os, "getuid") else 0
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


def load_config(config_path: str | Path | None = None, cwd: str | Path | None = None) -> LabmemoConfig:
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
    discovered_paths: set[Path] = set()
    for entry in data.get("bundles", []):
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        bpath = Path(expand(str(entry["path"]))).resolve()
        name = str(entry.get("name") or bpath.name.lstrip(".") or "bundle").strip()
        bundles.append(BundleConfig(name=name, path=bpath, readonly=bool(entry.get("readonly", False))))
        seen_paths.add(bpath)

    configured_default_bname = bundles[0].name if bundles else ""
    if cwd:
        auto = discover_bundle(Path(expand(str(cwd))).resolve())
        if auto and auto.path not in seen_paths:
            bundles.insert(0, auto)
            seen_paths.add(auto.path)
            discovered_paths.add(auto.path)
    def_dir = default_bundle_dir()
    if def_dir not in seen_paths and is_okf_bundle(def_dir):
        if not bundles or os.environ.get("LABMEMO_HOME") or os.environ.get("LABMEMO_BUNDLE"):
            bundles.insert(0, BundleConfig(name="personal", path=def_dir))
            seen_paths.add(def_dir)
            discovered_paths.add(def_dir)

    projects: list[ProjectBinding] = []
    default_bname = configured_default_bname or (bundles[0].name if bundles else "personal")
    for entry in data.get("projects", []):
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
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    return path


def _default_file_mode() -> int:
    cur = os.umask(0)
    os.umask(cur)
    return 0o666 & ~cur


def atomic_write(path: Path, text: str, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    if not private:
        with contextlib.suppress(OSError):
            existing_mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        mode = 0o600 if private else (existing_mode if existing_mode is not None else _default_file_mode())
        with contextlib.suppress(OSError):
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


@contextlib.contextmanager
def locked_bundle(bundle_root: Path) -> Iterator[None]:
    key = bundle_root.resolve()
    if _HELD_LOCKS.get(key, 0) > 0:
        _HELD_LOCKS[key] += 1
        try:
            yield
        finally:
            _HELD_LOCKS[key] -= 1
        return

    bundle_root.mkdir(parents=True, exist_ok=True)
    lock_path = bundle_root / ".labmemo.lock"
    created = not lock_path.exists()
    fh = None
    try:
        fh = open(lock_path, "a+", encoding="utf-8")
        if created:
            with contextlib.suppress(OSError):
                os.chmod(lock_path, _default_file_mode())
    except PermissionError:
        if lock_path.exists() and not lock_path.is_symlink() and lock_path.is_file():
            with contextlib.suppress(OSError):
                fh = open(lock_path, "r", encoding="utf-8")
        if fh is None:
            import hashlib

            fallback_dir = ensure_private_dir(default_cache_dir())
            digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:12]
            fh = open(fallback_dir / f"bundle-lock-{digest}.lock", "a+", encoding="utf-8")
    with fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        _HELD_LOCKS[key] = 1
        try:
            yield
        finally:
            _HELD_LOCKS.pop(key, None)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
