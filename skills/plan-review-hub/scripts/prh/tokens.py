"""The hub's token file: one format, one generator, for serve.py, hubctl and prh.state."""
import contextlib
import errno
import os
import secrets
import stat
import sys

# The lines that end <state>/.gitignore so git never offers the token for a commit:
# exact names, anchored to the state folder, so a --state at a project's root hides
# nothing else. token.tmp-* is the token's temporary write name.
BLOCK = ("# written by plan-review-hub: keep the hub's token out of git",
         "/token", "/token.for", "/token.tmp-*")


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
    record = (os.path.realpath(state) + "\n").encode("utf-8")
    tmp = os.path.join(state, "%s.tmp-%s" % (name, secrets.token_hex(8)))  # see BLOCK
    _write_private(tmp, record)  # a file already at that name makes it fail, untouched
    try:
        os.replace(tmp, os.path.join(state, name + ".for"))
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        raise


def ignore_own_files(state):
    """Create <state>/.gitignore holding BLOCK when there is none. One that is already
    there is only read, never written: unless its last lines are BLOCK, the hub warns
    on every start, naming the lines to add. A link is never followed. No git runs."""
    path = os.path.join(state, ".gitignore")
    try:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_BINARY", 0), 0o644)
        except FileExistsError:  # not the hub's: only read it
            why = _why_not_block(path)
        else:
            try:
                if os.name == "posix":  # the owner can read it whatever the umask, as git must
                    os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | 0o600)
                _write_all(fd, ("\n".join(BLOCK) + "\n").encode())
            finally:
                os.close(fd)
            return
    except OSError as exc:
        why = "it cannot be read or made (%s)" % (exc.strerror or exc)
    if why:
        print("warning: %s: %s, and the hub never changes a .gitignore it did not just make. "
              "If this folder is in a git repository, end that file with these lines to keep "
              "the hub's token out of git:\n%s" % (path, why, "\n".join(BLOCK)), file=sys.stderr)


def _why_not_block(path):
    """None when path is a plain file whose last non-empty lines are BLOCK, else why
    not. Only reads, never through a link (lstat, then O_NOFOLLOW where there is one),
    and never waits on a FIFO (O_NONBLOCK)."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return "it is not a plain file"
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)  # not on Windows
    with open(path, "rb", opener=lambda name, mode: os.open(name, mode | flags)) as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            return "it is not a plain file"
        if st.st_size > 1 << 20:  # git skips one over 100 MiB; this also bounds the read
            return "it is too large for the hub to check"
        text = f.read()
    # a BOM, at most one CR per line (as git removes) and trailing blank lines are allowed
    lines = [line[:-1] if line.endswith(b"\r") else line
             for line in text.removeprefix(b"\xef\xbb\xbf").split(b"\n")]
    while lines and not lines[-1]:
        lines.pop()
    if lines[-len(BLOCK):] != [line.encode() for line in BLOCK]:
        return "it does not end with the hub's lines"
    return None


def _write_all(fd, data):
    while data:
        written = os.write(fd, data)
        if not written:
            raise OSError(errno.EIO, "a write stopped short")
        data = data[written:]


def ensure_token(state, fresh=False):
    """Create <state>/token (0600) if missing. A token copied from another state
    directory would also open that hub, so it is replaced: when fresh (a foreign
    server.json was found) or when <state>/token.for names another directory.
    Returns True if an existing token was replaced. First makes git ignore the token
    files (ignore_own_files), so a new token is never on disk unignored."""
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
    token = (secrets.token_urlsafe(18) + "\n").encode()
    tmp = "%s.tmp-%s" % (path, secrets.token_hex(8))  # ignored, see BLOCK
    _write_private(tmp, token)
    try:
        try:
            os.link(tmp, path)
        except OSError as exc:
            if exc.errno not in _CANNOT_LINK:  # FileExistsError included: kept below
                raise
            # only if new: a concurrent start's token stays. Left as it is on failure, as
            # on main: another start may already have replaced it, so it isn't ours to remove
            _write_private(path, token, remove_on_failure=False)
            print("note: the new token could not be linked into place (%s), so it was "
                  "written in place, not atomically" % (exc.strerror or exc), file=sys.stderr)
    except FileExistsError:
        pass  # a concurrent start's token is in place: keep it
    finally:  # only this writer's own file; one a killed start left is private and ignored
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)


# what os.link raises where it can't make a hard link (FAT, exFAT, some network
# filesystems; Windows FAT says EINVAL). Any other error fails the start.
_CANNOT_LINK = {errno.EPERM, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                errno.EXDEV, errno.EINVAL}


def _write_private(path, data, remove_on_failure=True):
    """Make path, only if new (FileExistsError otherwise, and that file is left alone),
    and write data whole to it, synced to disk. If anything fails after path is made
    and remove_on_failure is set (a temporary name no one else can hold), it is
    removed, so only a killed process leaves it short. It is 0600 whatever the
    umask: on POSIX the mode is set on the descriptor, never by a name that could
    meanwhile be a link. Windows can't say 0600, and its os.fchmod needs a handle that
    can read attributes."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        if remove_on_failure:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
        raise
