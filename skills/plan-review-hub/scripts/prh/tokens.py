"""The hub's token file: one format, one generator, for serve.py, hubctl and prh.state."""
import contextlib
import errno
import os
import secrets
import stat
import sys

# The block that must end <state>/.gitignore so git never offers the token for a
# commit: exact names, anchored to the state folder, so a --state that is a project's
# own folder hides nothing else. token.tmp-* is the token's temporary write name.
# Git's last matching rule wins, so a negation anywhere before the block loses.
IGNORED = ("/token", "/token.for", "/token.tmp-*")
BLOCK = ("# written by plan-review-hub: keep the hub's token out of git",) + IGNORED


class HubError(Exception):
    pass


def read_token(state):
    try:
        with open(os.path.join(state, "token"), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def token_from_file(path):
    """The token in path. Fails closed, so a missing token never yields an open hub."""
    try:
        with open(path, encoding="utf-8") as f:
            token = f.read().strip()
    except (OSError, ValueError) as exc:
        raise HubError("cannot read the token file (%s)" % exc)
    if not token:
        raise HubError("token file %s is empty" % path)
    return token


def made_for(state, name):
    """The state directory <state>/<name> was made for, as <name>.for records it
    (a canonical path), or None when there is no record. A copied state directory
    keeps the original's record, so its files show up as another directory's."""
    try:
        # newline="": a path can hold a CR, or end in a space; only the newline
        # mark_made_for wrote is removed (an older record may have none)
        with open(os.path.join(state, name + ".for"), encoding="utf-8", newline="") as f:
            return f.read().removesuffix("\n")
    except FileNotFoundError:
        return None


def mark_made_for(state, name):
    """Record that <state>/<name> belongs to this state directory (see made_for). The
    record is written whole, then put in place, so a concurrent start never reads it
    empty and takes the state for a copy. Every writer writes the same record, so
    replacing is safe. It is always 0600 (an older, wider one only narrows), and a
    file already at the temporary name is never touched: making it fails instead."""
    tmp = os.path.join(state, "%s.tmp-%s" % (name, secrets.token_hex(8)))  # see IGNORED
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(os.path.realpath(state) + "\n")
        os.replace(tmp, os.path.join(state, name + ".for"))
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        raise


def ignore_own_files(state):
    """Make <state>/.gitignore end with BLOCK: create it, or append the block when the
    file does not already end with it, never editing or reordering the user's lines.
    Git reads a .gitignore in any folder, so no git command is needed. Anything but a
    plain file of its own (a link, a hard link, a folder, a FIFO) or one that cannot be
    read and written is left alone with a warning: writing through it could change a
    file outside the state folder. A file replaced while the hub works on it (an
    editor's save) is looked at again, up to 3 times."""
    path = os.path.join(state, ".gitignore")
    for _ in range(3):
        try:
            why = _end_with_block(path)
        except FileExistsError:  # made in the gap between looking and creating
            continue
        except OSError as exc:
            why = exc.strerror or str(exc)
        if why is not _AGAIN:
            if why:
                _cannot_ignore(path, why)
            return
    _cannot_ignore(path, "it kept changing while the hub wrote to it")


_AGAIN = object()  # _end_with_block: the file changed under it, look again
_NOT_PLAIN = "it is not a plain file of its own"


def _end_with_block(path):
    """One attempt at ignore_own_files: None when path ends with BLOCK, _AGAIN when it
    was replaced meanwhile, otherwise why it is left alone. Without O_NOFOLLOW
    (Windows) a link put in place after the lstat is followed, so the file opened
    must be the one lstat saw, and it must still be path's after the write."""
    flags = (os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    seen = _identity(path)
    if seen is None:
        flags |= os.O_CREAT | os.O_EXCL  # a link made meanwhile fails, never followed
    elif not _plain(seen):
        return _NOT_PLAIN
    fd = os.open(path, flags, 0o666)
    try:
        st = os.fstat(fd)
        if not _plain(st):
            return _NOT_PLAIN
        if seen is not None and _key(seen) != _key(st):
            return _AGAIN
        text = b"".join(iter(lambda: os.read(fd, 65536), b""))
        # at most one CR per line, as git removes: never looser than git
        lines = [line[:-1] if line.endswith(b"\r") else line
                 for line in text.removeprefix(b"\xef\xbb\xbf").split(b"\n")]
        while lines and not lines[-1]:
            lines.pop()
        if lines[-len(BLOCK):] == [line.encode() for line in BLOCK]:
            return None
        data = (b"\n" if text and not text.endswith(b"\n") else b"") + "\n".join(BLOCK).encode() + b"\n"
        if _key(_identity(path)) != _key(st):
            return _AGAIN
        while data:
            written = os.write(fd, data)
            if not written:
                return "a write to it stopped short"
            data = data[written:]
        # replaced while written (an editor renamed it to a backup): the new file next
        return None if _key(_identity(path)) == _key(st) else _AGAIN
    finally:
        os.close(fd)


def _identity(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _key(st):
    return st and (st.st_dev, st.st_ino)


def _plain(st):
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _cannot_ignore(path, why):
    # A warning, not a refusal: without git the hub cannot tell whether this folder is
    # in a repository at all, and the token is no more exposed than before.
    print("warning: cannot make %s ignore the hub's token (%s). If this folder is in a "
          "git repository, end it with these lines: %s" % (path, why, " ".join(IGNORED)),
          file=sys.stderr)


def ensure_token(state, fresh=False):
    """Create <state>/token (0600) if missing. A token copied from another state
    directory would also open that hub, so it is replaced: when fresh (a foreign
    server.json was found) or when <state>/token.for names another directory.
    Returns True if an existing token was replaced. First makes <state>/.gitignore
    ignore the token (ignore_own_files), so git never sees it unignored."""
    path = os.path.join(state, "token")
    ignore_own_files(state)
    # a token from before token.for existed has no record: adopt it
    fresh = fresh or made_for(state, "token") not in (None, os.path.realpath(state))
    replaced = fresh and os.path.exists(path)
    if replaced:
        os.remove(path)
    if not os.path.lexists(path):
        _put_new_token(path)
    os.chmod(path, 0o600)
    if not read_token(state).strip():
        raise HubError("%s is empty; delete it and start again" % path)
    mark_made_for(state, "token")
    return replaced


def _put_new_token(path):
    """Write a new token to a private file of its own, then link it into place, so
    path is never seen empty or half written, even after a crash. A link never
    replaces: a concurrent start that got there first keeps its token."""
    tmp = "%s.tmp-%s" % (path, secrets.token_hex(8))  # ignored, see IGNORED
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            token = secrets.token_urlsafe(18) + "\n"
            f.write(token)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
        except OSError as exc:
            if exc.errno not in _NO_HARD_LINKS:
                raise
            _write_new(path, token)
            print("note: this filesystem has no hard links, so the new token was written "
                  "in place, not atomically", file=sys.stderr)
    except FileExistsError:
        pass  # a concurrent start's token is in place: keep it
    finally:  # only this writer's own file; one a killed start left is private and ignored
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)


# what os.link raises on a filesystem without hard links (exFAT, FAT, some network ones)
_NO_HARD_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV}


def _write_new(path, token):
    """The write without a link: create path only if new (a concurrent start that got
    there first keeps its token), then write it."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
        f.flush()
        os.fsync(f.fileno())
