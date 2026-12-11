"""Contained hub assets shared by the HTTP route, Markdown and the version poll."""
import collections
import contextlib
import errno
import hashlib
import os
import stat
import threading
from time import monotonic

from .config import CFG, _abs
from .markdown import _INLINE_SVG, _within


def _safe_relative_file(rel):
    return bool(rel and not rel.startswith("/") and "\\" not in rel and "\0" not in rel
                and ".." not in rel.split("/"))


HUB_ASSET_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_DIR_FD = (os.scandir in os.supports_fd and os.open in os.supports_dir_fd
           and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"))
_warning_lock = threading.Lock()
_warn_after = float("-inf")


def _warn_unopenable_directory(error):
    # A hub may have no asset root, and a directory may disappear during a scan.
    # The no-follow checks also deliberately refuse links.
    if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
        return
    global _warn_after
    with _warning_lock:
        now = monotonic()
        if now >= _warn_after:
            _warn_after = now + 60
            print("  [warning] asset folder could not be opened or listed")


def _open_directory(path, parent=None, access=os.O_RDONLY):
    try:
        return os.open(path, access | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        _warn_unopenable_directory(error)
        raise


def _asset_root(plans=None):
    plans = (plans or _abs(CFG["plansDir"])).rstrip(os.sep) or os.sep
    return os.path.join(os.path.realpath(os.path.dirname(plans)), "assets")


def _asset_type(rel, full, inline):
    if inline:
        match = _INLINE_SVG.fullmatch(f"![](/hub-assets/{rel})") if full.lower().endswith(".svg") else None
        return ".svg" if match and match[2] == rel else None
    stem, dot, suffix = full.rsplit(os.sep, 1)[-1].rpartition(".")
    ext = dot + suffix.lower()
    return ext if ext in HUB_ASSET_TYPES and stem.strip(".") else None


def _asset_realpath(root, rel):
    if os.path.realpath(root) == root:
        full = os.path.realpath(os.path.join(root, rel))
        if _within(root, full):
            return full
    return None


def hub_asset_file(rel, *, inline=False, root=None, entry=None, directory=None):
    """Resolve the requested asset and its type. A walk can supply a no-follow
    stat for a directory entry whose parent is already open and checked."""
    try:
        if entry is None:
            if not _safe_relative_file(rel):
                return None
            root = _asset_root() if root is None else root
            full = _asset_realpath(root, rel)
            if not full:
                return None
        else:
            full = rel.rsplit("/", 1)[-1]
        ext = (None if inline is True else _asset_type(rel, full, False)) or (
            None if inline is False else _asset_type(rel, full, True))
        if ext:
            if entry is None:
                st = (os.stat(full, follow_symlinks=False) if directory is None
                      else _asset_stat(root, full, directory))
            elif entry.name == full:
                st = entry.stat(follow_symlinks=False)
            else:
                st = (os.stat(full, dir_fd=directory, follow_symlinks=False) if isinstance(directory, int)
                      else os.lstat(os.path.join(directory, full)))
                if not os.path.samestat(st, entry.stat(follow_symlinks=False)):
                    return None
            if stat.S_ISREG(st.st_mode) and st.st_mode & 0o444:
                return full, ext, st
    except (OSError, ValueError):
        pass
    return None


@contextlib.contextmanager
def _asset_directory(path, parent=None):
    """Pin the directory before scanning it, and refuse links at each descent."""
    if _DIR_FD:
        fd = _open_directory(path, parent)
        try:
            yield fd
        finally:
            os.close(fd)
    elif os.name == "nt":
        # Windows has no dir_fd. A handle opened without FILE_SHARE_DELETE
        # prevents replacing the directory while a path-based scan uses it.
        import ctypes
        from ctypes import wintypes

        create = ctypes.windll.kernel32.CreateFileW
        create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        create.restype = wintypes.HANDLE
        close = ctypes.windll.kernel32.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        full = os.path.join(parent, path) if parent else path
        # FILE_LIST_DIRECTORY, share read/write, OPEN_EXISTING, and
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT.
        handle = create(full, 0x01, 3, None, 3, 0x02200000, None)
        if handle == wintypes.HANDLE(-1).value:
            error = ctypes.WinError()
            _warn_unopenable_directory(error)
            raise error
        try:
            st = os.lstat(full)
            if not stat.S_ISDIR(st.st_mode) or st.st_file_attributes & 0x400:
                raise OSError("asset directory is a reparse point")
            yield full
        finally:
            close(handle)
    else:
        raise OSError("no secure directory traversal on this platform")


@contextlib.contextmanager
def _asset_root_directory(root):
    parent_path, name = os.path.split(root)
    if _DIR_FD:
        # Search permission on the hub's parent is enough to open a known child.
        search = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))
        parent = _open_directory(parent_path, access=search)
        try:
            directory = _open_directory(name, parent)
        finally:
            os.close(parent)
        try:
            yield directory
        finally:
            os.close(directory)
    else:
        with _asset_directory(parent_path) as parent, _asset_directory(name, parent) as directory:
            yield directory


@contextlib.contextmanager
def _asset_location(root, full, directory):
    # Containment has already been checked. A different spelling of the root
    # on a case-insensitive volume has the same number of path components.
    parts = full.split(os.sep)[len(root.split(os.sep)):]
    if isinstance(directory, int):
        parent = directory
        try:
            for part in parts[:-1]:
                child = _open_directory(part, parent)
                if parent != directory:
                    os.close(parent)
                parent = child
            yield parent, parts[-1] if parts else "."
        finally:
            if parent != directory:
                os.close(parent)
        return
    with contextlib.ExitStack() as dirs:
        for part in parts[:-1]:
            directory = dirs.enter_context(_asset_directory(part, directory))
        yield directory, parts[-1] if parts else "."


def _asset_stat(root, full, directory):
    with _asset_location(root, full, directory) as (directory, name):
        if isinstance(directory, int):
            return os.stat(name, dir_fd=directory, follow_symlinks=False)
        return os.lstat(os.path.join(directory, name))


def read_hub_asset(rel, *, inline=False):
    """Read a resolved file from the pinned asset root, with its checked type."""
    try:
        root = _asset_root()
        with _asset_root_directory(root) as directory:
            found = hub_asset_file(rel, inline=inline, root=root, directory=directory)
            if not found:
                return None
            full, ext, st = found
            with _asset_location(root, full, directory) as (parent, name):
                if isinstance(parent, int):
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    file = open(fd, "rb")
                else:
                    file = open(os.path.join(parent, name), "rb")
                with file:
                    opened = os.fstat(file.fileno())
                    if stat.S_ISREG(opened.st_mode) and os.path.samestat(st, opened):
                        return ext, file.read()
    except (OSError, ValueError):
        pass
    return None


def _asset_versions(root, directory, root_stat):
    """The files addressable through /hub-assets and Markdown SVG inlining."""
    pending = []
    parents = collections.defaultdict(list)
    populated = set()
    subdirs = []

    def visit(parent, name, rel, identity, depth):
        with _asset_directory(name, parent) as child:
            st = os.fstat(child) if isinstance(child, int) else os.stat(child)
            child_id = (st.st_dev, st.st_ino)
            parents[child_id].append(identity)
            yield from walk(child, rel + "/", child_id, depth)

    def walk(directory, prefix, identity, depth):
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    rel = prefix + entry.name
                    if "\\" in entry.name:
                        continue
                    try:
                        if entry.is_symlink() or (os.name == "nt" and entry.stat(
                                follow_symlinks=False).st_file_attributes & 0x400):
                            pending.append((identity, rel))
                        elif entry.is_dir(follow_symlinks=False):
                            if depth < 32:
                                yield from visit(directory, entry.name, rel, identity, depth + 1)
                            else:
                                # Resume from the pinned root after releasing this
                                # chain's directory and scandir descriptors.
                                subdirs.append((rel, identity))
                        else:
                            found = hub_asset_file(rel, inline=None, entry=entry)
                            if not found:
                                # A case-insensitive volume may accept a spelling
                                # that has a servable suffix (e.g. ſ → s).
                                alias = entry.name.casefold()
                                if alias != entry.name:
                                    found = hub_asset_file(prefix + alias, inline=None, entry=entry,
                                                           directory=directory)
                            if found:
                                populated.add(identity)
                                yield rel, found[2]
                    except (OSError, ValueError):
                        continue
        except OSError as error:
            _warn_unopenable_directory(error)
            return

    yield from walk(directory, "", (root_stat.st_dev, root_stat.st_ino), 0)
    while subdirs:
        rel, identity = subdirs.pop()
        full = os.path.join(root, *rel.split("/"))
        try:
            with _asset_location(root, full, directory) as (parent, name):
                yield from visit(parent, name, rel, identity, 0)
        except OSError:
            continue
    aliases = []
    for identity, rel in pending:
        found = hub_asset_file(rel, inline=None, root=root, directory=directory)
        if found:
            populated.add(identity)
            yield rel, found[2]
        else:
            try:
                prefix, _, name = rel.rpartition("/")
                alias = name.casefold()
                if alias != name:
                    spelling = "/".join(filter(None, (prefix, alias)))
                    found = hub_asset_file(spelling, inline=None, root=root, directory=directory)
                    if found and os.path.samestat(
                            _asset_stat(root, os.path.join(root, rel), directory),
                            _asset_stat(root, os.path.join(root, spelling), directory)):
                        populated.add(identity)
                        yield rel, found[2]
                        continue
                full = _asset_realpath(root, rel)
                if full:
                    st = _asset_stat(root, full, directory)
                    if stat.S_ISDIR(st.st_mode):
                        target = (st.st_dev, st.st_ino)
                        parents[target].append(identity)
                        aliases.append((target, rel))
            except (OSError, ValueError):
                continue
    remaining = list(populated)
    while remaining:
        for parent in parents[remaining.pop()]:
            if parent not in populated:
                populated.add(parent)
                remaining.append(parent)
    for target, rel in aliases:
        if target in populated:
            yield rel + "/", target


def file_version(st):
    """What tells one version of a file from the next without reading it: a file
    replaced with text of the same size and its old mtime has a new inode, and one
    rewritten in place and given its old mtime back has a new ctime (not on Windows,
    where ctime is when the file was made)."""
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns


_ASSET_TTL = 2
_asset_lock = threading.Lock()
_asset_cache = None


def asset_fingerprint():
    """Cache the shared asset scan for two seconds for this hub and open root."""
    global _asset_cache
    plans = _abs(CFG["plansDir"])
    root = _asset_root(plans)
    try:
        with _asset_root_directory(root) as directory:
            st = os.fstat(directory) if isinstance(directory, int) else os.stat(directory)
            key = plans, root, st.st_dev, st.st_ino, getattr(st, "st_birthtime", None)
            with _asset_lock:
                now = monotonic()
                if _asset_cache and _asset_cache[0] == key and now < _asset_cache[1]:
                    return _asset_cache[2]
                # Combine hashes independently of enumeration order.
                combined = 0
                for name, value in _asset_versions(root, directory, st):
                    version = file_version(value) if isinstance(value, os.stat_result) else value
                    digest = hashlib.sha1(repr((name, version)).encode()).digest()
                    combined ^= int.from_bytes(digest, "big")
                fingerprint = combined.to_bytes(20, "big")
                _asset_cache = key, monotonic() + _ASSET_TTL, fingerprint
                return fingerprint
    except (OSError, ValueError):
        return bytes(20)
