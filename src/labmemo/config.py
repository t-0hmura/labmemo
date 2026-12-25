"""Unified Vault configuration, 3-tier clearance (`personal` / `shared` / `isolated`), and POSIX/NFS locks."""

from __future__ import annotations

import _thread
import contextlib
import fcntl
import json
import os
import re
import stat

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any, Iterable, Iterator

from .text import detect_secret, short_hash

DEFAULT_CONFIG = "~/.config/labmemo/config.json"
SHARED_CONFIG_REL = os.path.join(".labmemo", "config.json")
DEFAULT_MAX_CHARS = 2400

# Primary documented top-level keys of v0.2 config.json
KNOWN_CONFIG_KEYS = frozenset(
    {
        "user",
        "language",
        "projects",
        "spaces",
        "skills",
        "bookshelves",
        "shelf_types",
        "knowledge",
        "rules",
        "excludes",
        "isolated",
        "max_chars",
    }
)
# Advanced / compatibility keys accepted cleanly so multi-project lab harnesses run natively on labmemo
ADVANCED_CONFIG_KEYS = frozenset(
    {
        "keywords",
        "core_rules",
        "domain_rules",
        "scenes",
        "restricted_lists",
        "keep_prompts",
        "state_dir",
        "cache_dir",
        "index_dir",
        "timezone",
        "path_aliases",
        "decisions_project",
        "sources",
        "exclude_paths",
        "hook",
        "store",
        "words",
        "record",
        "write_project_files",
        "records_dir",
        "sessions",
        "judge",
        "ledger",
        "search",
        "space",
    }
)

# Keys permitted inside a shared/team Vault's <root>/.labmemo/config.json (strictly relative data paths)
SHARED_ALLOWED_KEYS = frozenset(
    {
        "language",
        "isolated",
        "projects",
        "skills",
        "bookshelves",
        "shelf_types",
        "knowledge",
        "rules",
        "scenes",
        "keywords",
        "excludes",
        "sources",
    }
)
# Dangerous or personal-only keys explicitly stripped and flagged if found in a shared config
SHARED_FORBIDDEN_KEYS = frozenset(
    {"judge", "sessions", "user", "cache_dir", "state_dir", "index_dir", "spaces", "restricted_lists"}
)

# Directories under the default store ~/.labmemo that never hold labmemo 0.1 record files
LEGACY_STORE_SKIP = frozenset({"cache", "state", "bookshelf", "knowledge", "skills", "inbox", "index", "tmp"})

NETWORK_FS_TYPES = frozenset(
    {
        "nfs", "nfs4", "lustre", "gpfs", "cifs", "smb", "smb3", "smbfs", "afs", "fuse.sshfs",
        "beegfs", "ceph", "fuse.ceph", "glusterfs", "fuse.glusterfs", "wekafs", "panfs", "9p",
    }
)  # fmt: skip
WORKER_ENV_VARS = ("LABMEMO_WORKER", "HARNESS_SUBAGENT", "SHIELD_WORKER")

# Structural labels for writing new Markdown sections/entries (parsing always accepts BOTH languages)
LABELS: dict[str, dict[str, str]] = {
    "en": {
        "purpose": "Purpose",
        "state": "State",
        "todo": "Open work",
        "constraints": "Constraints",
        "decisions_title": "Decisions",
        "default_topic": "Decisions",
        "rejected": "Rejected",
        "log_title": "Log",
        "incident_prefix": "incident: ",
        "done_prefix": "completed: ",
        "rule": "Rule",
        "on": "On",
        "replaces": "replaces",
        "corrects": "corrects",
        "depends": "depends",
        "evidence": "evidence",
        "reopen_when": "reopen_when",
        "by": "by",
        "promoted_from": "promoted_from",
        "must_heading": "Required",
    },
    "ja": {
        "purpose": "目的と結論",
        "state": "現状",
        "todo": "今後の作業",
        "constraints": "本 project 固有の制約",
        "decisions_title": "決定",
        "default_topic": "方針と設計",
        "rejected": "却下",
        "log_title": "作業履歴",
        "incident_prefix": "incident：",
        "done_prefix": "完了：",
        "rule": "指示",
        "on": "対象",
        "replaces": "置き換え",
        "corrects": "訂正",
        "depends": "前提",
        "evidence": "根拠",
        "reopen_when": "再検討条件",
        "by": "記録者",
        "promoted_from": "昇格元",
        "must_heading": "必須",
    },
}


class ConfigError(ValueError):
    """Raised when configuration or cross-vault clearance rules are violated."""


def expand(path: str, base: str | None = None) -> str:
    """Expand ``~`` and environment variables, resolving relative paths from ``base``."""
    p = os.path.expanduser(os.path.expandvars(path))
    if not os.path.isabs(p) and base:
        p = os.path.join(base, p)
    return os.path.abspath(p)


def is_within(child: str, parent: str) -> bool:
    """Return True if ``child`` resolves inside ``parent`` (following symlinks)."""
    rc = os.path.realpath(child)
    rp = os.path.realpath(parent)
    return rc == rp or rc.startswith(rp.rstrip(os.sep) + os.sep)


def _umask() -> int:
    cur = os.umask(0)
    os.umask(cur)
    return cur


def new_entry_mode(parent: str, *, is_dir: bool, lock: bool = False) -> int:
    """Mode for a new file or directory under ``parent``. Existing entries are never re-moded.

    The umask default, widened to group read/write inside a setgid group-writable directory (a team vault),
    and narrowed to what ``parent`` grants its group and others (`02770` NDA vault, `0700` personal vault).
    A file in a sticky directory (`inbox/`) stays writable by its owner only, except lock files.
    """
    base = (0o777 if is_dir else 0o666) & ~_umask()
    try:
        pm = stat.S_IMODE(os.stat(parent).st_mode)
    except OSError:
        return base
    if pm & stat.S_ISGID:
        if is_dir:
            base |= stat.S_ISGID
        if pm & 0o020:
            base |= 0o770 if is_dir else 0o660
            if pm & stat.S_ISVTX and not is_dir and not lock:
                base &= ~0o020
    if not pm & 0o040:
        base &= ~0o070
    if not pm & 0o004:
        base &= ~0o007
    return base


def makedirs_for(path: str, *, shared: bool = False, sticky: bool = False, mode: int | None = None) -> None:
    """Create directory ``path`` and its missing parents; an existing directory keeps its mode.

    ``mode`` sets the new directory's mode exactly (`labmemo init --shared` passes `02775`, or `02770` for an
    isolated vault). Otherwise the mode follows the parent (:func:`new_entry_mode`), so a directory made later in a
    Git clone of a vault is not widened; ``sticky`` adds the sticky bit.
    """
    if os.path.isdir(path):
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent and parent != path and not os.path.exists(parent):
        makedirs_for(parent, shared=shared)
    if mode is None:
        mode = new_entry_mode(parent, is_dir=True)
        if sticky:
            mode |= stat.S_ISVTX
    try:
        os.mkdir(path)
    except FileExistsError:
        return
    with contextlib.suppress(OSError):
        os.chmod(path, mode)


# Lock files this process holds: real path -> [thread lock, open file, depth]
_HELD_LOCKS: dict[str, list[Any]] = {}
_HELD_GUARD = _thread.allocate_lock()
os.register_at_fork(after_in_child=_HELD_LOCKS.clear)  # a forked child holds none of its parent's locks


@contextlib.contextmanager
def locked_dir(directory: str, lock_name: str = ".record.lock", *, shared: bool | None = None) -> Iterator[str]:
    """Acquire an NFS-compatible exclusive ``fcntl.lockf`` advisory lock in ``directory``.

    A nested call for the same lock file re-enters the lock already held: POSIX drops every lock a process holds on a
    file as soon as any descriptor of that file is closed, so a second descriptor would release the outer lock.
    Threads of one process take the lock in turn."""
    makedirs_for(directory, shared=bool(shared))
    lock_path = os.path.join(directory, lock_name)
    with _HELD_GUARD:
        held = _HELD_LOCKS.setdefault(os.path.realpath(lock_path), [_thread.RLock(), None, 0])
    held[0].acquire()
    try:
        if held[2] == 0:
            try:
                try:
                    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                    with contextlib.suppress(OSError):
                        os.fchmod(fd, new_entry_mode(directory, is_dir=False, lock=True))
                except FileExistsError:
                    fd = os.open(lock_path, os.O_RDWR)
            except PermissionError as exc:
                raise ConfigError(
                    f"Cannot open lock file {lock_path}: check UNIX group/write permissions on {directory}"
                ) from exc
            f = os.fdopen(fd, "r+", encoding="utf-8")
            try:
                fcntl.lockf(f.fileno(), fcntl.LOCK_EX)
            except BaseException:
                f.close()
                raise
            held[1] = f
        held[2] += 1
        try:
            yield lock_path
        finally:
            held[2] -= 1
            if held[2] == 0:
                f, held[1] = held[1], None
                with contextlib.suppress(OSError):
                    fcntl.lockf(f.fileno(), fcntl.LOCK_UN)
                f.close()
    finally:
        held[0].release()


def atomic_write(
    path: str,
    content: str,
    *,
    shared: bool | None = None,
    private: bool = False,
    mode: int | None = None,
    within: str | None = None,
) -> None:
    """Atomically write UTF-8 text to ``path`` via sibling temp file + ``os.replace``.

    An existing file keeps its mode; a new file gets ``mode``, `0600` with ``private``, or :func:`new_entry_mode`.
    A symlink is written through to its target, except in a shared vault (``shared``) where the target must sit in
    the link's own directory. With ``within``, the file finally written must resolve inside that directory.
    """
    import tempfile

    abs_path = os.path.abspath(path)
    if os.path.islink(abs_path):
        target = os.path.realpath(abs_path)
        if shared and os.path.dirname(target) != os.path.realpath(os.path.dirname(abs_path)):
            raise ConfigError(f"Refusing to write through symlink {abs_path} -> {target} in a shared vault")
        abs_path = target
    if within is not None and not is_within(abs_path, within):
        raise ConfigError(f"Refusing to write {abs_path}: outside {within}")
    parent = os.path.dirname(abs_path)
    makedirs_for(parent, shared=bool(shared))
    try:
        target_mode = stat.S_IMODE(os.stat(abs_path).st_mode)
    except OSError:
        target_mode = 0o600 if private else mode if mode is not None else new_entry_mode(parent, is_dir=False)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
            os.fchmod(fh.fileno(), target_mode)
        os.replace(tmp_path, abs_path)
    finally:
        if os.path.exists(tmp_path):
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def _mount_fstypes(table: str = "/proc/mounts") -> list[tuple[str, str]]:
    """Mount points and their filesystem types, the longest mount point first.

    An ``autofs`` row is only the trigger of an automounted directory, and the filesystem mounted over it is listed
    later with the same mount point: the later row of a mount point wins and ``autofs`` rows are left out."""
    mounted: dict[str, str] = {}
    if os.path.isfile(table):
        try:
            with open(table, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 3 and parts[2].lower() != "autofs":
                        mnt = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[1])
                        mounted[mnt] = parts[2].lower()
        except OSError:
            pass
    return sorted(mounted.items(), key=lambda item: len(item[0]), reverse=True)


def is_network_fs(path: str) -> bool:
    real = os.path.realpath(path)
    for mnt, fstype in _mount_fstypes():
        if real == mnt or real.startswith(mnt.rstrip("/") + "/") or mnt == "/":
            return fstype in NETWORK_FS_TYPES
    return False


def local_index_dir(explicit: str | None = None, *, need_write: bool = True) -> str:
    """Return a private host-local directory for per-vault SQLite WAL files, never on NFS.

    A candidate that cannot be written (a read-only sandbox) is skipped. With ``need_write`` false, the first
    existing candidate that can be read is returned instead, for opening an index read-only.

    A directory labmemo creates, and its own ``labmemo-<uid>`` under the temporary directory, are `0700`. An existing
    directory named by the configuration or the environment keeps its mode and is used only when nobody else can
    write to it."""
    uid = os.getuid()
    candidates: list[str] = []
    env_dir = os.environ.get("LABMEMO_CACHE_DIR") or os.environ.get("LABMEMO_INDEX_DIR")
    if explicit:
        candidates.append(expand(explicit))
    if env_dir:
        candidates.append(expand(env_dir))
    sys_tmp = os.environ.get("TMPDIR") or os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"
    named = set(candidates)  # directories the user chose: their mode is the user's
    candidates.append(os.path.join(sys_tmp, f"labmemo-{uid}"))
    candidates.append(f"/tmp/labmemo-{uid}")

    for cand in candidates:
        probe = cand if os.path.exists(cand) else os.path.dirname(cand)
        if is_network_fs(probe):
            continue
        try:
            existed = os.path.isdir(cand)
            if not need_write:
                st = os.lstat(cand)
                if stat.S_ISDIR(st.st_mode) and st.st_uid == uid and os.access(cand, os.R_OK | os.X_OK):
                    return cand
                continue
            os.makedirs(cand, mode=0o700, exist_ok=True)
            st = os.lstat(cand)
            if not (stat.S_ISDIR(st.st_mode) and st.st_uid == uid):
                continue
            if existed and cand in named:
                if stat.S_IMODE(st.st_mode) & 0o022:
                    continue  # others can write there: not a place for a private index
            else:
                os.chmod(cand, 0o700)
            if not os.access(cand, os.W_OK | os.X_OK):
                continue  # a read-only mount or sandbox: the index cannot be built here
            return cand
        except OSError:
            continue
    raise ConfigError(
        "No private local directory for the index (tried " + ", ".join(candidates) + "): "
        "set LABMEMO_CACHE_DIR to a directory you own on a local disk"
    )


class ProjectSpec:
    __slots__ = ("name", "space", "root", "track_file", "aliases", "domains", "summary")

    def __init__(
        self,
        name: str,
        space: str,
        root: str,
        track_file: str = "",
        aliases: tuple[str, ...] = (),
        domains: tuple[str, ...] = (),
        summary: str = "",
    ) -> None:
        self.name = name
        self.space = space
        self.root = root
        self.track_file = track_file
        self.aliases = aliases
        self.domains = domains
        self.summary = summary

    @property
    def qualified(self) -> str:
        return self.name if self.space == "personal" else f"{self.space}/{self.name}"

    @property
    def status_path(self) -> str:
        return self.track_file or os.path.join(self.root, "AGENTS.md")


class Space:
    """A self-contained Vault (`personal`, shared lab/team vault, or `isolated` NDA vault)."""

    def __init__(
        self,
        name: str,
        root: str,
        config_path: str,
        shared: bool,
        isolated: bool = False,
        language: str = "en",
    ) -> None:
        self.name = name
        self.root = root
        self.config_path = config_path
        self.shared = shared
        self.isolated = isolated
        self.language = language
        self.projects: dict[str, ProjectSpec] = {}
        self.skills_dirs: list[str] = []
        self.bookshelves: list[str] = []
        self.shelf_types: list[str] = ["paper", "thesis", "slides", "poster", "document", "form"]
        self.knowledge: list[str] = []
        self.rules_files: list[str] = []
        self.scenes_files: list[str] = []
        self.keyword_files: list[str] = []
        self.domain_rules: dict[str, str] = {}
        self.core_rules: str = ""
        self.decisions_project: str = ""
        self.excludes: list[str] = []
        self.warnings: list[str] = []

    @property
    def default_knowledge_dir(self) -> str:
        for k in self.knowledge:
            if k not in self.skills_dirs and (os.path.isdir(k) or not k.endswith(".md")):
                return k
        if self.shared:
            return os.path.join(self.root, "knowledge")
        if os.path.realpath(self.config_path) != os.path.realpath(expand(DEFAULT_CONFIG)):
            return os.path.join(os.path.dirname(self.config_path), "knowledge")
        return expand("~/.labmemo/knowledge")

    @property
    def default_bookshelf_dir(self) -> str:
        if self.bookshelves:
            return self.bookshelves[0]
        if self.shared:
            return os.path.join(self.root, "bookshelf")
        if os.path.realpath(self.config_path) != os.path.realpath(expand(DEFAULT_CONFIG)):
            return os.path.join(os.path.dirname(self.config_path), "bookshelf")
        return expand("~/.labmemo/bookshelf")

    @property
    def inbox_dir(self) -> str:
        return os.path.join(self.root, "inbox")

    def db_signature(self) -> str:
        return (
            f"{self.name}:{os.path.realpath(self.root)}:{self.isolated}:{sorted(self.projects)}:"
            f"{self.skills_dirs}:{self.bookshelves}:{self.knowledge}:{self.rules_files}:"
            f"{self.scenes_files}:{self.keyword_files}"
        )


class Workspace:
    def __init__(
        self,
        *,
        config_path: str,
        user: str,
        language: str,
        max_chars: int,
        state_dir: str,
        keep_prompts: bool,
        personal: Space,
        shared_spaces: dict[str, Space],
        active_space: str,
        personal_excludes: list[str],
        restricted_roots: set[str] | None = None,
        restricted_files: set[str] | None = None,
        path_aliases: dict[str, str] | None = None,
        warnings: list[str] | None = None,
        index_dir: str = "",
        restricted_unreadable: bool = False,
        project_writes_off: bool = False,
    ) -> None:
        self.index_dir = index_dir
        self.restricted_unreadable = restricted_unreadable
        self.project_writes_off = project_writes_off
        self.config_path = config_path
        self.user = user
        self.language = language
        self.max_chars = max_chars
        self.state_dir = state_dir
        self.keep_prompts = keep_prompts
        self.personal = personal
        self.shared_spaces = shared_spaces
        self.active_space = active_space
        self.personal_excludes = personal_excludes
        self.restricted_roots = restricted_roots if restricted_roots is not None else set()
        self.restricted_files = restricted_files if restricted_files is not None else set()
        self.path_aliases = path_aliases if path_aliases is not None else {}
        self.warnings = warnings if warnings is not None else []

    @property
    def spaces(self) -> dict[str, Space]:
        out = {"personal": self.personal}
        out.update(self.shared_spaces)
        return out

    @property
    def is_worker(self) -> bool:
        return any(bool(os.environ.get(v)) for v in WORKER_ENV_VARS)

    def is_hidden_for_caller(self, path: str) -> bool:
        """Hide restricted files/projects from worker subagents when configured via ``restricted_lists``.

        A configured list that cannot be read hides everything from workers.
        """
        if not self.is_worker:
            return False
        if self.restricted_unreadable:
            return True
        if not self.restricted_roots and not self.restricted_files:
            return False
        real = os.path.realpath(path)
        if real in self.restricted_files:
            return True
        return any(is_within(real, root) for root in self.restricted_roots)

    def isolated_space_containing(self, path: str) -> Space | None:
        """Return the mounted isolated vault whose root contains ``path`` (symlinks resolved), if any."""
        for sp in self.shared_spaces.values():
            if sp.isolated and is_within(path, sp.root):
                return sp
        return None

    def unjoined_isolated_root(self, path: str) -> str:
        """The isolated vault at or above ``path`` that is not mounted here, or "" (:func:`unmounted_isolated_root`)."""
        return unmounted_isolated_root(path, {os.path.realpath(sp.root) for sp in self.shared_spaces.values()})

    def may_index(self, space: Space, path: str) -> bool:
        """Whether ``path`` may be read into ``space``: a shared vault takes only files that resolve inside its
        root, and no vault takes a file that resolves inside another, isolated vault."""
        if space.shared and not is_within(path, space.root):
            return False
        iso = self.isolated_space_containing(path)
        return iso is None or iso.name == space.name

    def display_path(self, path: str) -> str:
        if not path or not self.path_aliases:
            return path
        real = os.path.realpath(path)
        for src_prefix, canon_prefix in sorted(self.path_aliases.items(), key=lambda kv: len(kv[0]), reverse=True):
            if real == src_prefix:
                return canon_prefix
            if real.startswith(src_prefix.rstrip(os.sep) + os.sep):
                return canon_prefix.rstrip(os.sep) + real[len(src_prefix.rstrip(os.sep)) :]
        return path

    def visible_spaces(self, space_filter: str | None = None) -> list[Space]:
        """Enforce 3-tier clearance scopes across per-vault SQLite databases:
        - Explicit ``--space <name>`` -> only that vault.
        - Inside an ``isolated`` NDA vault -> ONLY that NDA vault (even if ``space_filter == 'all'``).
        - Inside a shared team/lab vault -> ONLY that shared vault (personal notes never mix in).
        - Inside ``personal`` (or ``--space all`` from personal) -> ``personal`` + non-isolated shared vaults.
        """
        active_sp = self.spaces.get(self.active_space, self.personal)
        if space_filter and space_filter != "all":
            if space_filter not in self.spaces:
                raise ConfigError(f"Unknown space: {space_filter!r} (available: {', '.join(self.spaces)})")
            if active_sp.isolated and space_filter != active_sp.name:
                raise ConfigError(
                    f"Clearance boundary: active space '{active_sp.name}' is isolated and cannot query '{space_filter}'"
                )
            return [self.spaces[space_filter]]

        if active_sp.isolated:
            return [active_sp]
        if self.active_space != "personal" and self.active_space in self.shared_spaces:
            return [self.shared_spaces[self.active_space]]
        return [self.personal, *(sp for sp in self.shared_spaces.values() if not sp.isolated)]

    def all_indexed_spaces(self) -> list[Space]:
        return [self.personal, *self.shared_spaces.values()]

    def all_skills_dirs(self) -> list[str]:
        """Ordered list of custom skill directories from personal and non-isolated shared vaults."""
        out: list[str] = []
        for sp in [self.personal, *(s for s in self.shared_spaces.values() if not s.isolated)]:
            for sdir in sp.skills_dirs:
                if os.path.isdir(sdir) and not self.is_excluded(sdir) and sdir not in out:
                    out.append(sdir)
        return out

    def resolve_project(self, name_or_path: str, *, space: str | None = None, for_write: bool = False) -> ProjectSpec:
        """Resolve a project among the vaults this session may see (:meth:`visible_spaces`).

        ``<space>/<project>`` and an existing filesystem path (written with a separator or a leading ``.`` or ``~``)
        select any visible vault. A bare name or alias selects any visible vault for reading, and only the active
        vault with ``for_write``; a project name wins over an alias. A name that matches nothing is unknown: it is
        never read as a path below the current directory. A project hidden from the caller resolves as unknown.
        """
        if for_write and self.project_writes_off:
            raise ConfigError(
                f"{self.config_path} sets \"write_project_files\": false (labmemo 0.1 kept records in its store). "
                "labmemo 0.2 writes AGENTS.md, DECISIONS.md and LOG.md in the project directory: "
                "remove the key to allow that"
            )
        target = name_or_path.strip()
        if space and space != "all":
            cand_spaces = self.visible_spaces(space)
        else:
            cand_spaces = self.visible_spaces()
        found: ProjectSpec | None = None
        path_form = target.startswith((".", "~", os.sep))

        def in_vault(sp: Space, name: str) -> ProjectSpec | None:
            """The project of ``sp`` called ``name``: every exact name before any alias."""
            low_name = name.lower()
            for p in sp.projects.values():
                if p.name.lower() == low_name:
                    return p
            return next((p for p in sp.projects.values() if low_name in (a.lower() for a in p.aliases)), None)

        # `<vault>/<project>`: the vault name decides. It never falls back to a name elsewhere or to a path.
        if "/" in target and not path_form:
            sp_name, _, pr_name = target.partition("/")
            if sp_name in self.spaces:
                owner = next((sp for sp in cand_spaces if sp.name == sp_name), None)
                found = in_vault(owner, pr_name) if owner is not None else None
                if found is None or self.is_hidden_for_caller(found.root):
                    raise ConfigError(f"Unknown project: {name_or_path!r}")
                return found

        # A bare name: exact project names of every candidate vault before aliases
        if not path_form and os.sep not in target:
            low = target.lower()
            named = [sp for sp in cand_spaces if sp.name == self.active_space] if for_write and not space else cand_spaces
            found = next((p for sp in named for p in sp.projects.values() if p.name.lower() == low), None)
            if found is None:
                by_alias = [p for sp in named for p in sp.projects.values() if low in (a.lower() for a in p.aliases)]
                if for_write and len(by_alias) > 1:
                    raise ConfigError(
                        f"Alias {name_or_path!r} names more than one project "
                        f"({', '.join(p.qualified for p in by_alias)}): use the project name"
                    )
                found = by_alias[0] if by_alias else None

        # A path (written as one: it holds a separator or starts with `.` or `~`) that exists inside a project
        elif os.path.exists(expand(target)):
            abs_p = expand(target)
            for sp in cand_spaces:
                for p in sp.projects.values():
                    if is_within(abs_p, p.root) and (found is None or len(p.root) > len(found.root)):
                        found = p
        if found is None or self.is_hidden_for_caller(found.root):
            if found is None and for_write and not space:
                low = target.lower()
                for sp in cand_spaces:
                    if any(p.name.lower() == low or low in (a.lower() for a in p.aliases) for p in sp.projects.values()):
                        raise ConfigError(
                            f"Project {name_or_path!r} belongs to vault '{sp.name}': "
                            f"write there with `--space {sp.name}` or as '{sp.name}/{target}'"
                        )
            raise ConfigError(f"Unknown project: {name_or_path!r}")
        return found

    def project_for_cwd(self, cwd: str | None = None) -> ProjectSpec | None:
        here = os.path.abspath(cwd or os.getcwd())
        best: ProjectSpec | None = None
        for sp in self.visible_spaces():
            for p in sp.projects.values():
                if is_within(here, p.root):
                    if best is None or len(p.root) > len(best.root):
                        best = p
        return best

    def is_excluded(self, path: str) -> bool:
        """Personal ``excludes`` ALWAYS take priority across every vault. An entry is a path (it excludes what lies
        inside it) or a glob (it excludes what matches it and what lies inside a match)."""
        real = os.path.realpath(path)

        def hit(ex: str) -> bool:
            if not any(c in ex for c in "*?["):
                return is_within(real, ex)
            from fnmatch import fnmatchcase

            return fnmatchcase(real, ex) or fnmatchcase(real, ex.rstrip(os.sep) + os.sep + "*")

        if any(hit(ex) for ex in self.personal_excludes):
            return True
        return any(is_within(real, sp.root) and any(hit(ex) for ex in sp.excludes) for sp in self.shared_spaces.values())

    def space_db_path(self, space_name: str) -> str:
        """Return the dedicated host-local SQLite file path for vault ``space_name`` (`0600`)."""
        sp = self.spaces[space_name]
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", space_name)[:24] or "vault"
        h = short_hash(f"{os.path.realpath(self.config_path)}|{sp.db_signature()}", 10)
        return os.path.join(self.local_index_dir(), f"vault-{safe}-{h}-v2.sqlite")

    def local_index_dir(self, *, need_write: bool = True) -> str:
        """The host-local index directory, honoring the ``index_dir`` / ``cache_dir`` configuration keys."""
        if not need_write:
            return local_index_dir(self.index_dir or None, need_write=False)
        chosen = local_index_dir(self.index_dir or None)
        wanted = self.index_dir or os.environ.get("LABMEMO_CACHE_DIR") or os.environ.get("LABMEMO_INDEX_DIR")
        if wanted and os.path.realpath(expand(wanted)) != os.path.realpath(chosen):
            note = (
                f"index directory {expand(wanted)} is on a network filesystem or open to other users; "
                f"the index is kept in {chosen}"
            )
            if note not in self.warnings:
                self.warnings.append(note)
        return chosen

    def owns_path(self, space: Space, path: str) -> bool:
        """Whether a record file at ``path`` (symlinks resolved, the file may not exist yet) belongs to ``space``:
        inside the root of a shared or isolated vault; for the personal vault, outside every mounted vault."""
        if space.shared:
            return is_within(path, space.root)
        return not any(is_within(path, sp.root) for sp in self.shared_spaces.values())

    def index_db_path(self) -> str:
        return self.space_db_path(self.active_space if self.active_space in self.spaces else "personal")

    def check_shared_write(
        self,
        target_space: Space,
        text: str,
        *,
        source_space: str = "",
    ) -> None:
        """Clearance & sanitization gate for writes and promotions:
        1. Credentials are rejected in all vaults.
        2. Records from an ``isolated`` NDA vault cannot be promoted or copied into any other vault.
        3. Shared vault writes reject unpromoted personal IDs, ``isolated`` vault IDs/paths, and private home paths.
        """
        sec = detect_secret(text)
        if sec:
            raise ConfigError(f"Refusing write containing {sec}")

        if source_space and source_space in self.spaces and source_space != target_space.name:
            src_sp = self.spaces[source_space]
            if src_sp.isolated:
                raise ConfigError(
                    f"Clearance boundary: records from isolated vault '{src_sp.name}' cannot move to '{target_space.name}'"
                )

        # Prevent cross-contamination from any isolated NDA vault into another vault
        for iso_name, iso_sp in self.shared_spaces.items():
            if not iso_sp.isolated or iso_name == target_space.name:
                continue
            # Any record of the isolated vault: decisions, constraints, notes, bookshelf items, log entries
            if re.search(rf"(?<![A-Za-z0-9_./-]){re.escape(iso_name)}/[^\s:/]+:\S", text, re.I):
                raise ConfigError(
                    f"Clearance boundary: cannot reference isolated vault '{iso_name}' inside '{target_space.name}'"
                )
            if not is_within(target_space.root, iso_sp.root) and (
                iso_sp.root in text or os.path.realpath(iso_sp.root) in text
            ):
                raise ConfigError(
                    f"Clearance boundary: contains path from isolated vault '{iso_name}'"
                )

        if not target_space.shared:
            return

        shared_proj_names = {p.lower() for p in target_space.projects}
        for p_name, p_spec in self.personal.projects.items():
            if re.search(rf"\bpersonal/{re.escape(p_name)}:D[-\w]+\b", text, re.I):
                raise ConfigError(
                    f"Refusing shared write: references unpromoted personal ID 'personal/{p_name}' "
                    f"(use `labmemo promote` first)"
                )
            if p_name.lower() not in shared_proj_names:
                if re.search(rf"(?<![A-Za-z0-9_/-]){re.escape(p_name)}:(?:D|S)[-\w]+\b", text, re.I):
                    raise ConfigError(
                        f"Refusing shared write: references personal project '{p_name}' "
                        f"outside shared space '{target_space.name}'"
                    )
            if not is_within(p_spec.root, target_space.root) and p_spec.root in text:
                raise ConfigError(f"Refusing shared write: contains private personal path '{p_spec.root}'")

        home = os.path.realpath(os.path.expanduser("~"))
        for tok in re.findall(r"(?:~/[A-Za-z0-9._/-]*|/[A-Za-z0-9._/-]+)", text):
            cleaned = tok.rstrip(".,;:)]}\"'")
            expanded = os.path.realpath(os.path.expanduser(cleaned))
            if not is_within(expanded, home):
                continue
            if is_within(expanded, target_space.root):
                # A copy of the vault under the home directory: the path differs for every member
                rel = os.path.relpath(expanded, os.path.realpath(target_space.root))
                raise ConfigError(
                    f"Refusing shared write: '{cleaned}' is a path under your home directory; "
                    f"write it relative to the vault root ('{rel}')"
                )
            raise ConfigError(
                f"Refusing shared write: contains private home path '{cleaned}' outside '{target_space.root}'"
            )


def _read_json_dict(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise ConfigError(f"{path}: invalid JSON ({exc})") from exc
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: configuration root must be a JSON object")
    return data


def _names(value: Any, label: str, warnings: list[str]) -> tuple[str, ...]:
    """A list of names from a configuration value: a list of strings, or one string. Other types are reported."""
    if value is None or value == "" or value == []:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return tuple(v for v in value if v)
    warnings.append(f"{label} must be a list of strings; the value is ignored")
    return ()


def unmounted_isolated_root(path: str, mounted: Iterable[str], seen: dict[str, str] | None = None) -> str:
    """The nearest directory at or above ``path`` that holds the configuration of an isolated vault and is not one of
    the ``mounted`` vault roots (real paths), or "". A configuration that cannot be read counts as isolated.

    ``seen`` caches the answer per directory across calls."""
    roots = set(mounted)
    trail: list[str] = []
    cur = os.path.realpath(path)
    found = ""
    while True:
        if seen is not None and cur in seen:
            found = seen[cur]
            break
        trail.append(cur)
        cfg = os.path.join(cur, SHARED_CONFIG_REL)
        if cur not in roots and os.path.isfile(cfg):
            try:
                isolated = _read_json_dict(cfg).get("isolated", False) is not False
            except ConfigError:
                isolated = True
            if isolated:
                found = cur
                break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    if seen is not None:
        for d in trail:
            seen[d] = found
    return found


def load_projects_tsv(tsv_path: str, space_name: str, base: str, *, enforce_root: str | None = None) -> dict[str, ProjectSpec]:
    out: dict[str, ProjectSpec] = {}
    if not os.path.isfile(tsv_path):
        return out
    try:
        with open(tsv_path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.rstrip("\r\n") for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    except OSError:
        return out
    if not lines:
        return out
    headers = [h.strip().lower() for h in lines[0].split("\t")]

    def col_idx(*names: str) -> int:
        for n in names:
            if n in headers:
                return headers.index(n)
        return -1

    i_name = col_idx("project", "name", "名前")
    i_alias = col_idx("aliases", "alias", "別名")
    i_path = col_idx("path", "root", "track", "dir")
    i_dom = col_idx("domain", "domains", "分野")
    i_sum = col_idx("summary", "description", "中身")
    if i_name < 0 or i_path < 0:
        i_name, i_path = 0, 1

    for row_line in lines[1:]:
        cols = row_line.split("\t")
        if max(i_name, i_path) >= len(cols):
            continue
        pname = cols[i_name].strip()
        raw_target = cols[i_path].strip().split("#", 1)[0]
        if not pname or not raw_target:
            continue
        if enforce_root and os.path.isabs(os.path.expanduser(raw_target)):
            continue
        full = expand(raw_target, base)
        if enforce_root and not is_within(full, enforce_root):
            continue
        track_file = ""
        if full.endswith(".md"):
            track_file = full
            proot = os.path.dirname(full)
        else:
            proot = full
        aliases: tuple[str, ...] = ()
        if 0 <= i_alias < len(cols) and cols[i_alias].strip():
            aliases = tuple(
                a.strip() for a in re.split(r"[,、/・]+", cols[i_alias]) if a.strip() and a.strip() != pname
            )
        domains: tuple[str, ...] = ()
        if 0 <= i_dom < len(cols) and cols[i_dom].strip():
            domains = tuple(d.strip() for d in re.split(r"[,、/・]+", cols[i_dom]) if d.strip())
        summary = cols[i_sum].strip() if 0 <= i_sum < len(cols) else ""
        if os.path.isdir(proot):
            out[pname] = ProjectSpec(pname, space_name, proot, track_file, aliases, domains, summary)
    return out


def _load_restricted_files(
    paths: list[str], base: str, unreadable: list[str] | None = None
) -> tuple[set[str], set[str]]:
    """Read ``restricted_lists`` files (first column: a path). A list that cannot be read goes to ``unreadable``."""
    roots: set[str] = set()
    files: set[str] = set()
    for raw_p in paths:
        fp = expand(raw_p, base)
        if not os.path.isfile(fp) or not os.access(fp, os.R_OK):
            if unreadable is not None:
                unreadable.append(fp)
            continue
        try:
            with open(fp, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    first = s.split("\t", 1)[0].strip()
                    if not first or first in ("path", "project", "dir", "root"):
                        continue
                    cand = expand(first, base)
                    if os.path.isdir(cand):
                        roots.add(os.path.realpath(cand))
                    elif os.path.exists(cand) or first.startswith(("/", "~")):
                        files.add(os.path.realpath(cand))
        except OSError:
            pass
    return roots, files


def _populate_space_sources(
    sp: Space,
    raw: dict[str, Any],
    base: str,
    *,
    enforce_root: str | None = None,
    path_aliases: dict[str, str] | None = None,
) -> None:
    def accept_path(raw_p: str, label: str) -> str | None:
        if enforce_root and os.path.isabs(os.path.expanduser(raw_p)):
            sp.warnings.append(f"{sp.config_path}: ignored non-relative {label} path {raw_p!r} in shared vault")
            return None
        full = expand(raw_p, base)
        if enforce_root and not is_within(full, enforce_root):
            sp.warnings.append(f"{sp.config_path}: ignored {label} path {raw_p!r} escaping shared vault root")
            return None
        return full

    if isinstance(raw.get("isolated"), bool):
        sp.isolated = sp.isolated or bool(raw["isolated"])

    raw_projects = raw.get("projects")
    if isinstance(raw_projects, str):
        tsv_p = accept_path(raw_projects, "projects table")
        if tsv_p:
            sp.projects.update(load_projects_tsv(tsv_p, sp.name, base, enforce_root=enforce_root))
    elif isinstance(raw_projects, dict):
        for name, val in raw_projects.items():
            if isinstance(val, str):
                p_dir, aliases, domains = accept_path(val, f"project {name}"), (), ()
            elif isinstance(val, dict) and isinstance(val.get("path"), str):
                p_dir = accept_path(val["path"], f"project {name}")
                where = f"{sp.config_path}: project {name!r}"
                aliases = _names(val.get("aliases"), f"{where}: 'aliases'", sp.warnings)
                domains = _names(val.get("domains") or val.get("domain"), f"{where}: 'domains'", sp.warnings)
            else:
                sp.warnings.append(f"{sp.config_path}: project {name!r} needs a path; the entry is ignored")
                continue
            if p_dir:
                sp.projects[str(name)] = ProjectSpec(str(name), sp.name, p_dir, "", aliases, domains)

    if isinstance(raw.get("shelf_types"), list):
        for item in raw["shelf_types"]:
            if isinstance(item, str):
                cleaned = re.sub(r"[\s/]+", "-", item.strip().lower()).strip("-")
                if re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", cleaned) and cleaned not in sp.shelf_types:
                    sp.shelf_types.append(cleaned)

    list_targets = (
        ("skills", sp.skills_dirs),
        ("bookshelves", sp.bookshelves),
        ("knowledge", sp.knowledge),
        ("rules", sp.rules_files),
        ("scenes", sp.scenes_files),
        ("keywords", sp.keyword_files),
        ("excludes", sp.excludes),
    )
    for key, dest in list_targets:
        vals = raw.get(key)
        if isinstance(vals, str):
            vals = [vals]
        if isinstance(vals, list):
            for item in vals:
                if isinstance(item, str):
                    p = accept_path(item, key)
                    if p and p not in dest:
                        dest.append(p)

    # Auto-discover standard Vault directories (`skills`, `bookshelf`/`papers`, `knowledge`, `RULES.md`) in shared vaults
    if sp.shared:
        for sub_name, dest in (
            ("skills", sp.skills_dirs),
            ("bookshelf", sp.bookshelves),
            ("papers", sp.bookshelves),
            ("knowledge", sp.knowledge),
        ):
            cand_d = os.path.join(sp.root, sub_name)
            if os.path.isdir(cand_d) and cand_d not in dest:
                if is_within(cand_d, sp.root):
                    dest.append(cand_d)
                else:
                    sp.warnings.append(f"{sp.config_path}: ignored directory {sub_name!r} resolving outside the vault root")
        rules_md = os.path.join(sp.root, "RULES.md")
        if os.path.isfile(rules_md) and rules_md not in sp.rules_files:
            if is_within(rules_md, sp.root):
                sp.rules_files.append(rules_md)
            else:
                sp.warnings.append(f"{sp.config_path}: ignored 'RULES.md' resolving outside the vault root")

    for sdir in sp.skills_dirs:
        if sdir not in sp.knowledge:
            sp.knowledge.append(sdir)

    if isinstance(raw.get("core_rules"), str):
        p = accept_path(raw["core_rules"], "core_rules")
        if p:
            sp.core_rules = p
            if p not in sp.rules_files:
                sp.rules_files.append(p)

    if isinstance(raw.get("domain_rules"), dict):
        for dom, rpath in raw["domain_rules"].items():
            if isinstance(rpath, str):
                p = accept_path(rpath, f"domain_rules[{dom}]")
                if p:
                    sp.domain_rules[str(dom)] = p
                    if p not in sp.rules_files:
                        sp.rules_files.append(p)

    if isinstance(raw.get("decisions_project"), str):
        sp.decisions_project = raw["decisions_project"].strip()

    if isinstance(raw.get("exclude_paths"), list) and not enforce_root:
        for item in raw["exclude_paths"]:
            if isinstance(item, str) and item.strip():
                p = expand(item, base)  # may hold a glob (`~/notes/private*`), see Workspace.is_excluded
                if p not in sp.excludes:
                    sp.excludes.append(p)

    # Note: NEVER walk ~/.labmemo directly (v0.1 stored thousands of cache files under ~/.labmemo/cache)!
    store = accept_path(raw["store"], "store") if isinstance(raw.get("store"), str) else None
    default_store = store is not None and os.path.realpath(store) == os.path.realpath(expand("~/.labmemo"))
    if store is not None and not default_store:
        if os.path.isdir(store) and os.path.basename(store.rstrip(os.sep)) != ".labmemo" and store not in sp.knowledge:
            sp.knowledge.append(store)
    elif not sp.shared:
        # The directories `record note` / `record shelf` write to by default (Space.default_*_dir)
        is_default = os.path.realpath(sp.config_path) == os.path.realpath(expand(DEFAULT_CONFIG))
        home_dir = expand("~/.labmemo") if is_default else os.path.dirname(sp.config_path)
        cand_kn = os.path.join(home_dir, "knowledge")
        if cand_kn not in sp.knowledge:
            sp.knowledge.append(cand_kn)
        cand_bs = os.path.join(home_dir, "bookshelf")
        if os.path.isdir(cand_bs) and cand_bs not in sp.bookshelves:
            sp.bookshelves.append(cand_bs)
        if is_default or default_store:
            # Records of labmemo 0.1 live in <store>/<project or _shared>/<id>.md under the default store ~/.labmemo
            legacy_root = expand("~/.labmemo")
            try:
                legacy = sorted(os.listdir(legacy_root))
            except OSError:
                legacy = []
            for name in legacy:
                cand = os.path.join(legacy_root, name)
                if name.startswith(".") or name in LEGACY_STORE_SKIP or not os.path.isdir(cand):
                    continue
                if cand not in sp.knowledge:
                    sp.knowledge.append(cand)

    default_kw = os.path.join(sp.default_knowledge_dir, "keywords.tsv")
    if os.path.isfile(default_kw) and default_kw not in sp.keyword_files:
        if not enforce_root or is_within(default_kw, enforce_root):
            sp.keyword_files.append(default_kw)

    raw_sources = raw.get("sources")
    if isinstance(raw_sources, list):
        for entry in raw_sources:
            if not isinstance(entry, dict):
                continue
            stype = str(entry.get("type") or "")
            spath = entry.get("path") or entry.get("home") or entry.get("root")
            if not isinstance(spath, str):
                continue
            full = accept_path(spath, f"source({stype})")
            if not full:
                continue
            if stype == "project":
                pname = str(entry.get("name") or os.path.basename(full))
                aliases = _names(entry.get("aliases"), f"{sp.config_path}: source {pname!r}: 'aliases'", sp.warnings)
                sp.projects.setdefault(pname, ProjectSpec(pname, sp.name, full, "", aliases))
            elif stype == "bookshelf":
                if full not in sp.bookshelves:
                    sp.bookshelves.append(full)
            elif stype == "markdown":
                if full not in sp.knowledge:
                    sp.knowledge.append(full)
            elif stype == "skills":
                if full not in sp.skills_dirs:
                    sp.skills_dirs.append(full)
                if full not in sp.knowledge:
                    sp.knowledge.append(full)
            elif stype == "rules":
                if full not in sp.rules_files:
                    sp.rules_files.append(full)
            elif stype == "harness" and not enforce_root:
                _import_harness_layout(sp, full, entry, path_aliases)


def _import_harness_layout(
    sp: Space,
    harness_root: str,
    entry: dict[str, Any],
    path_aliases: dict[str, str] | None,
) -> None:
    ptsv = expand(str(entry.get("map") or os.environ.get("HARNESS_PROJECTS") or "desk/projects.tsv"), harness_root)
    for k, v in load_projects_tsv(ptsv, sp.name, harness_root).items():
        sp.projects.setdefault(k, v)

    for sub, dest in (
        ("bookshelf", sp.bookshelves),
        ("knowledge", sp.knowledge),
        ("skills", sp.skills_dirs),
    ):
        cand = os.path.join(harness_root, sub)
        if os.path.isdir(cand) and cand not in dest:
            dest.append(cand)
    for sdir in sp.skills_dirs:
        if sdir not in sp.knowledge:
            sp.knowledge.append(sdir)

    core_md = os.environ.get("HARNESS_CORE") or os.path.join(harness_root, "AGENTS.md")
    if os.path.isfile(core_md):
        sp.core_rules = core_md
        if core_md not in sp.rules_files:
            sp.rules_files.append(core_md)

    res_md = os.environ.get("HARNESS_RESEARCH") or os.path.join(harness_root, "RESEARCH.md")
    if os.path.isfile(res_md):
        sp.domain_rules.setdefault("研究", res_md)
        if res_md not in sp.rules_files:
            sp.rules_files.append(res_md)

    orig_md = os.path.join(harness_root, "ORIGINS.md")
    if os.path.isfile(orig_md) and orig_md not in sp.knowledge:
        sp.knowledge.append(orig_md)

    scenes_tsv = os.environ.get("HARNESS_SCENES") or os.path.join(harness_root, "scenes.tsv")
    if os.path.isfile(scenes_tsv) and scenes_tsv not in sp.scenes_files:
        sp.scenes_files.append(scenes_tsv)

    if isinstance(entry.get("decisions_project"), str):
        sp.decisions_project = entry["decisions_project"]

    if path_aliases is not None:
        aliases = entry.get("aliases") or []
        if aliases and isinstance(aliases[0], str):
            canon = os.path.expanduser(aliases[0])
            path_aliases[os.path.realpath(harness_root)] = canon



def _load_shared_space(
    name: str,
    root_dir: str,
    personal_warnings: list[str],
    *,
    isolated_override: bool = False,
) -> Space:
    root = os.path.abspath(root_dir)
    cfg_path = os.path.join(root, SHARED_CONFIG_REL)
    sp = Space(name=name, root=root, config_path=cfg_path, shared=True, isolated=isolated_override)
    if not os.path.isfile(cfg_path):
        # Whether the vault is isolated is written in the missing file: until it is back, nothing leaves the vault
        if os.path.isdir(root) and not sp.isolated:
            sp.isolated = True
            sp.warnings.append(
                f"{cfg_path} is missing; vault {name!r} is treated as isolated until `labmemo init --shared {root}` restores it"
            )
            personal_warnings.extend(sp.warnings)
        for sub, dest in (
            ("skills", sp.skills_dirs),
            ("bookshelf", sp.bookshelves),
            ("papers", sp.bookshelves),
            ("knowledge", sp.knowledge),
            ("RULES.md", sp.rules_files),
        ):
            p = os.path.join(root, sub)
            if os.path.exists(p) and p not in dest:
                dest.append(p)
        for sdir in sp.skills_dirs:
            if sdir not in sp.knowledge:
                sp.knowledge.append(sdir)
        return sp

    try:
        loaded = _read_json_dict(cfg_path)
    except ConfigError as exc:
        sp.isolated = True
        sp.warnings.append(
            f"{exc}; vault {name!r} stays empty and is treated as isolated until its configuration is repaired"
        )
        personal_warnings.extend(sp.warnings)
        return sp
    raw: dict[str, Any] = {}
    for key, val in loaded.items():
        if key in SHARED_FORBIDDEN_KEYS:
            sp.warnings.append(f"{cfg_path}: stripped forbidden key {key!r} from shared vault config")
        elif key not in SHARED_ALLOWED_KEYS:
            sp.warnings.append(f"{cfg_path}: ignored unknown key {key!r} in shared vault config")
        else:
            raw[key] = val
    if "isolated" in raw and not isinstance(raw["isolated"], bool):
        sp.warnings.append(f"{cfg_path}: 'isolated' must be true or false; the vault is treated as isolated")
        sp.isolated = True
    lang = str(raw.get("language") or "en").lower()
    sp.language = "ja" if lang.startswith("ja") else "en"
    _populate_space_sources(sp, raw, root, enforce_root=root)
    personal_warnings.extend(sp.warnings)
    return sp


def default_user() -> str:
    env_u = (os.environ.get("LABMEMO_USER") or "").strip()
    if env_u:
        return env_u
    try:
        import getpass

        return getpass.getuser()
    except Exception:
        return "researcher"


def load_workspace(
    config_path: str | None = None,
    *,
    space: str | None = None,
    cwd: str | None = None,
) -> Workspace:
    """Load personal vault plus all mounted shared and isolated NDA vaults."""
    raw_path = config_path or os.environ.get("LABMEMO_CONFIG") or DEFAULT_CONFIG
    cfg_file = expand(raw_path)
    base = os.path.dirname(cfg_file)
    raw: dict[str, Any] = _read_json_dict(cfg_file) if os.path.isfile(cfg_file) else {}

    warnings: list[str] = []
    for k in raw:
        if k not in KNOWN_CONFIG_KEYS and k not in ADVANCED_CONFIG_KEYS:
            warnings.append(f"{cfg_file}: unknown configuration key {k!r}")

    lang_raw = str(raw.get("language") or "en").lower()
    language = "ja" if lang_raw.startswith("ja") else "en"
    user = (os.environ.get("LABMEMO_USER") or "").strip() or str(raw.get("user") or "").strip() or default_user()

    max_chars = DEFAULT_MAX_CHARS
    if isinstance(raw.get("max_chars"), int) and not isinstance(raw["max_chars"], bool) and raw["max_chars"] > 0:
        max_chars = raw["max_chars"]
    elif raw.get("max_chars") is not None:
        warnings.append(f"{cfg_file}: 'max_chars' must be a positive integer; using {DEFAULT_MAX_CHARS}")
    elif isinstance(raw.get("hook"), dict) and isinstance(raw["hook"].get("total_max"), int) and raw["hook"]["total_max"] > 0:
        max_chars = raw["hook"]["total_max"]

    state_dir = expand(
        str(raw.get("state_dir") or os.path.join(os.environ.get("XDG_STATE_HOME") or "~/.local/state", "labmemo")),
        base,
    )
    keep_prompts = bool(raw.get("keep_prompts", True))
    if isinstance(raw.get("hook"), dict) and "ledger" in raw["hook"]:
        keep_prompts = bool(raw["hook"]["ledger"])

    path_aliases: dict[str, str] = {}
    if isinstance(raw.get("path_aliases"), dict):
        for k, v in raw["path_aliases"].items():
            if isinstance(k, str) and isinstance(v, str):
                path_aliases[os.path.realpath(expand(k, base))] = v

    restricted_lists: list[str] = [str(x) for x in (raw.get("restricted_lists") or ()) if isinstance(x, str)]

    personal = Space(name="personal", root=base, config_path=cfg_file, shared=False, language=language)
    _populate_space_sources(
        personal,
        raw,
        base,
        enforce_root=None,
        path_aliases=path_aliases,
    )
    r_unreadable: list[str] = []
    r_roots, r_files = _load_restricted_files(restricted_lists, base, r_unreadable)
    for fp in r_unreadable:
        warnings.append(f"{cfg_file}: restricted list {fp} cannot be read; workers see nothing until it can")

    shared_spaces: dict[str, Space] = {}
    raw_spaces = raw.get("spaces")
    unused = "{}: vault entry {!r} in 'spaces' is not used: {}"
    if isinstance(raw_spaces, dict):
        for sname, sval in raw_spaces.items():
            if sname in ("personal", "all"):
                warnings.append(unused.format(cfg_file, sname, "the name is reserved"))
            elif isinstance(sval, str):
                shared_spaces[str(sname)] = _load_shared_space(str(sname), expand(sval, base), warnings)
            elif isinstance(sval, dict) and isinstance(sval.get("path"), str):
                iso_flag = sval.get("isolated", False) is not False
                shared_spaces[str(sname)] = _load_shared_space(
                    str(sname), expand(sval["path"], base), warnings, isolated_override=iso_flag
                )
            else:
                warnings.append(unused.format(cfg_file, sname, "it needs a 'path'"))
    elif isinstance(raw_spaces, list):
        for entry in raw_spaces:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str) and isinstance(entry.get("path"), str):
                sname = entry["name"]
                if sname in ("personal", "all"):
                    warnings.append(unused.format(cfg_file, sname, "the name is reserved"))
                else:
                    shared_spaces[sname] = _load_shared_space(
                        sname,
                        expand(entry["path"], base),
                        warnings,
                        isolated_override=entry.get("isolated", False) is not False,
                    )
            else:
                warnings.append(unused.format(cfg_file, entry, "it needs a 'name' and a 'path'"))
    elif raw_spaces is not None:
        warnings.append(f"{cfg_file}: 'spaces' must be an object; no vault is mounted")

    # A directory inside a mounted vault belongs to that vault: a personal registration there would put personal
    # records into the vault's files and open the personal vault to sessions working in it.
    for pname in list(personal.projects):
        for sp in shared_spaces.values():
            if is_within(personal.projects[pname].root, sp.root):
                kind = "isolated vault" if sp.isolated else "vault"
                warnings.append(
                    f"{cfg_file}: ignored personal project {pname!r} inside {kind} {sp.name!r}; "
                    f"register it there with `labmemo --space {sp.name} project add`"
                )
                del personal.projects[pname]
                break

    # The same for an isolated vault that was initialized or cloned but not joined: its own configuration says so
    mounted_roots = {os.path.realpath(sp.root) for sp in shared_spaces.values()}
    seen_dirs: dict[str, str] = {}
    for pname in list(personal.projects):
        loose = unmounted_isolated_root(personal.projects[pname].root, mounted_roots, seen_dirs)
        if loose:
            warnings.append(
                f"{cfg_file}: ignored personal project {pname!r} inside the isolated vault {loose}, "
                f"which is not joined; run `labmemo join {loose}`"
            )
            del personal.projects[pname]

    here = os.path.abspath(cwd or os.getcwd())
    loose = unmounted_isolated_root(here, mounted_roots, seen_dirs)
    if loose:
        warnings.append(f"{here} lies inside the isolated vault {loose}, which is not joined; run `labmemo join {loose}`")
    active_space = "personal"
    best_len = -1
    for sname, sp in shared_spaces.items():
        if is_within(here, sp.root) and len(sp.root) > best_len:
            active_space, best_len = sname, len(sp.root)
    in_isolated = next((sp for sp in shared_spaces.values() if sp.isolated and is_within(here, sp.root)), None)
    if in_isolated is not None:
        active_space = in_isolated.name
    else:
        for p in personal.projects.values():
            if is_within(here, p.root) and len(p.root) > best_len:
                active_space, best_len = "personal", len(p.root)

    if space and space != "all":
        if space != "personal" and space not in shared_spaces:
            raise ConfigError(f"Unknown space: {space!r}")
        cur_sp = personal if active_space == "personal" else shared_spaces.get(active_space)
        if cur_sp is not None and cur_sp.isolated and space != active_space:
            raise ConfigError(
                f"Clearance boundary: active directory belongs to isolated vault '{active_space}'; cannot switch to '{space}'"
            )
        active_space = space

    return Workspace(
        config_path=cfg_file,
        user=user,
        language=language,
        max_chars=max_chars,
        state_dir=state_dir,
        keep_prompts=keep_prompts,
        personal=personal,
        shared_spaces=shared_spaces,
        active_space=active_space,
        personal_excludes=list(personal.excludes),
        restricted_roots=r_roots,
        restricted_files=r_files,
        path_aliases=path_aliases,
        warnings=warnings,
        index_dir=expand(str(raw.get("index_dir") or raw.get("cache_dir")), base) if (raw.get("index_dir") or raw.get("cache_dir")) else "",
        restricted_unreadable=bool(r_unreadable),
        project_writes_off=raw.get("write_project_files") is False,
    )
