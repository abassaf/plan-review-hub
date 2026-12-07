"""The hub's token file: one format, one generator, kept outside the project.

serve.py --token auto and hubctl start keep the token in a folder of this user's,
keyed by the hub id in <state>/hub-id:

  macOS, Linux  ${XDG_STATE_HOME:-~/.local/state}/plan-review-hub/<hub-id>/token
  Windows       %LOCALAPPDATA%\\plan-review-hub\\<hub-id>\\token

A start refuses a folder that resolves into the project or the plans folder. Nothing
here asks git anything. A token an older version kept in <state>/token is moved there
on the next start, when one rename can do it.
"""
import contextlib
import errno
import ntpath
import os
import re
import secrets
import stat
import sys
import uuid

# 16 lowercase hex digits, as hub_id writes them; a hand-written file may add one newline
HUB_ID = re.compile(r"[0-9a-f]{16}\n?\Z")
COPIED = "note: new token for this copied state directory (the old one opens the original hub)"


class HubError(Exception):
    pass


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
    """Record that <state>/<name> belongs to this state directory (see made_for)."""
    with open(os.path.join(state, name + ".for"), "w", encoding="utf-8", newline="") as f:
        f.write(os.path.realpath(state) + "\n")


def _write(path, text, mode=None):
    """Replace path with text in one step: a temporary file of its own, then a rename,
    so a start cut short leaves the old file or the new one, never half of one. With
    no mode, the file is made as open() makes one: 0666 less the umask."""
    tmp = os.path.join(os.path.dirname(path), ".%s.tmp" % uuid.uuid4().hex)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        if mode is not None:
            os.chmod(tmp, mode)  # the umask may have narrowed it
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _locked(state):
    """Hold <state>/hub-id.lock: one start at a time, in any process, chooses the id.
    The system lets go of it when the process ends, however it ends."""
    fd = os.open(os.path.join(state, "hub-id.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing it lets go of the lock


def hub_id(state, replace=None):
    """This hub's random id, made once in <state>/hub-id and bound to the state
    directory's canonical path (hub-id.for). A copy elsewhere, an id with no record,
    or the id replace (one the caller found unusable) gets a new one. The choice is
    made under a lock and re-read there, so the first start to choose wins and one
    started at the same moment takes its id. Callers that share a process hold their
    own lock too."""
    path, real = os.path.join(state, "hub-id"), os.path.realpath(state)

    def usable():
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read().strip()
        except FileNotFoundError:
            return None
        return text if made_for(state, "hub-id") == real and text != replace else None
    found = usable()
    if found is None:
        os.makedirs(state, exist_ok=True)
        with _locked(state):
            found = usable()
            if found is None:
                found = uuid.uuid4().hex[:16]
                _write(path, found)  # the id first: a record alone never binds an old one
                mark_made_for(state, "hub-id")
    return found


def _stored_id(state):
    """The id in <state>/hub-id, or None when there is none. Anything but the exact
    format is refused, before hub_id could replace it: it names a folder."""
    path = os.path.join(state, "hub-id")
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            text = fh.read()
    except FileNotFoundError:
        return None
    if not HUB_ID.match(text):
        raise HubError("%s holds %r, not a hub id; delete it and start again (the hub then "
                       "gets a new id and token)" % (path, text[:40]))
    return text.rstrip("\n")


def user_folder():
    """This user's plan-review-hub folder, outside any project."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or ntpath.join(os.path.expanduser("~"), "AppData", "Local")
        # a drive (C:\) or a share (\\server\share), checked by hand: ntpath's answers
        # differ between Python versions (3.9 calls \rooted absolute)
        if not re.match(r"[A-Za-z]:[\\/]|[\\/]{2}[^\\/]+[\\/][^\\/]+", base):
            raise HubError("cannot find a folder of this user's for the hub token; set "
                           "LOCALAPPDATA to a full path with a drive or a \\\\server\\share, "
                           "outside the project")
        return ntpath.join(base, "plan-review-hub")
    base = os.environ.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):  # the XDG spec: a relative path is ignored
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    if not os.path.isabs(base):  # no home folder: a relative path would land in the project
        raise HubError("cannot find a folder of this user's for the hub token; set "
                       "XDG_STATE_HOME or HOME")
    return os.path.join(base, "plan-review-hub")


def _project(state):
    """The project state is in: the nearest folder above it with a .git entry (looked
    for, never asked of git), or else the folder state is in."""
    real = os.path.realpath(state)
    folder = os.path.dirname(real)
    while not os.path.lexists(os.path.join(folder, ".git")):
        if os.path.dirname(folder) == folder:
            return os.path.dirname(real)
        folder = os.path.dirname(folder)
    return folder


def _anchor(path):
    """(folder, its os.stat, names): the nearest folder at or above path that exists,
    resolved, and the names below it that do not exist yet, case-folded. Only a missing
    folder is passed over: any other error refuses the start."""
    path, names = os.path.realpath(path), []
    while True:
        try:
            return path, os.stat(path), names
        except FileNotFoundError:
            if os.path.dirname(path) == path:
                raise
            names.insert(0, os.path.basename(path).casefold())
            path = os.path.dirname(path)
        except OSError as exc:
            raise HubError("cannot check where %s is (%s); fix that and start again"
                           % (path, exc.strerror or exc))


def _refuse_inside(folder, state, plans):
    """Refuse a token folder that resolves into the project or the plans folder, where
    it could be committed, even when either does not exist yet. Folders are compared as
    files, so case and links do not hide one inside another; names that do not exist
    yet are compared case-folded."""
    guarded = [(name, _anchor(name)) for name in (_project(state), plans) if name]
    path, info, below = _anchor(folder)
    while True:
        for name, (_, other, names) in guarded:
            if os.path.samestat(info, other) and below[:len(names)] == names:
                raise HubError(
                    "the token folder %s is inside %s, where it could be committed; set "
                    "%s to a folder outside the project"
                    % (folder, name, "LOCALAPPDATA" if sys.platform == "win32" else "XDG_STATE_HOME"))
        if os.path.dirname(path) == path:
            return
        below.insert(0, os.path.basename(path).casefold())
        path = os.path.dirname(path)
        try:
            info = os.stat(path)
        except OSError as exc:
            raise HubError("cannot check where %s is (%s); fix that and start again"
                           % (path, exc.strerror or exc))


def _private_folder(path):
    """Make path (0700) if missing. Refuse one that is a link, not a folder, or
    another user's."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
        raise HubError("%s must be a folder of this user's, not a link; move it away and "
                       "start again" % path)
    os.chmod(path, 0o700)


def _token_folder(state, plans, root):
    """(folder, copied) for state's token: the folder is made 0700, with the record
    (token.for) that binds it to state. copied is True when state was copied from a
    hub that has a token, so state gets a new id and token of its own; so does a hub id
    whose folder records another state directory."""
    real = os.path.realpath(state)
    stored = _stored_id(state)  # checked before anything could replace it
    copied = bool(stored) and made_for(state, "hub-id") not in (None, real) \
        and os.path.isfile(os.path.join(root, stored, "token"))
    replace = None
    for _ in range(2):
        hid = hub_id(state, replace)
        if not HUB_ID.match(hid):
            raise HubError("%s holds %r, not a hub id; delete it and start again" % (
                os.path.join(state, "hub-id"), hid))
        folder = os.path.join(root, hid)
        owner = made_for(folder, "token")
        if owner in (None, real):
            break
        copied, replace = True, hid  # the id is another state directory's: never share its token
    else:
        raise HubError("%s belongs to another state directory (%s)" % (folder, owner))
    _refuse_inside(folder, state, plans)
    _private_folder(root)
    _private_folder(folder)
    if owner is None:
        _write(os.path.join(folder, "token.for"), real + "\n", 0o600)
    return folder, copied


def recorded_root(path, state):
    """The per-user folder that path, a token file hubctl recorded for state, is in; or
    None unless path has the exact shape <folder>/plan-review-hub/<state's own hub id>/token
    and that hub id's folder records state (token.for). It only reads."""
    real = os.path.realpath(state)
    try:
        hid = _stored_id(state)
    except (HubError, OSError):
        return None
    folder = os.path.dirname(path)
    root = os.path.dirname(folder)
    if (not hid or not os.path.isabs(path) or os.path.normpath(path) != path
            or os.path.basename(path) != "token" or os.path.basename(folder) != hid
            or os.path.basename(root) != "plan-review-hub"
            or made_for(state, "hub-id") != real or made_for(folder, "token") != real):
        return None
    return root


def _open_no_follow(path):
    return open(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), encoding="utf-8")


def _migrate(old, new, links, say):
    """Move the token from <state>/token (old) to new with one rename, so it is in
    exactly one place throughout. True when it is at new; False when it stays at old,
    with a warning: it has other names (links), or new is on another file system."""
    rotate = "rotate it: delete %s and start the hub again" % old
    if links > 1:
        say("warning: the hub token in %s has other names (hard links), so it stays there, "
            "inside the project. Remove the other names, then %s." % (old, rotate))
        return False
    try:
        os.replace(old, new)
    except FileNotFoundError:  # another start moved it first
        if os.path.isfile(new) and made_for(os.path.dirname(new), "token") == os.path.realpath(os.path.dirname(old)):
            return True
        raise HubError("%s went away during the start; start again" % old)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise HubError("cannot move %s to %s (%s); it was left where it was"
                           % (old, new, exc.strerror or exc))
        say("warning: the hub token is still in %s, inside the project: %s is on another file "
            "system, so it was not moved. Move it there yourself, or %s." % (old, new, rotate))
        return False
    say("note: moved the hub token from %s to %s, outside the project. If it was ever "
        "committed, rotate it: delete %s and start the hub again." % (old, new, new))
    os.chmod(new, 0o600)
    return True


def _keep(old):
    """old, the regular file <state>/token, made 0600 as it is used where it is."""
    try:
        os.chmod(old, 0o600)
    except OSError as exc:
        raise HubError("cannot make %s private (%s); fix its permissions and start again"
                       % (old, exc.strerror or exc))
    return old


def _create(path):
    """Make path with a new token (0600) unless it is there. The token is written under
    a private name in the same folder and linked into place: a start cut short never
    leaves an empty or half token, and one started at the same moment keeps the first."""
    if not os.path.lexists(path):
        tmp = os.path.join(os.path.dirname(path), ".%s.tmp" % uuid.uuid4().hex)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(18) + "\n")
            os.chmod(tmp, 0o600)  # the umask may have narrowed it
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
            except OSError as exc:  # no half state: no record without its token
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(os.path.dirname(path), "token.for"))
                raise HubError("cannot link the new token into %s (%s): the hub's token folder "
                               "must be on a file system with hard links; set %s to one that has "
                               "them" % (path, exc.strerror or exc, "LOCALAPPDATA" if
                                         sys.platform == "win32" else "XDG_STATE_HOME"))
        finally:
            os.unlink(tmp)
    os.chmod(path, 0o600)
    if not _read(path):
        raise HubError("%s is empty; delete it and start again" % path)


def ensure_token(state, fresh=False, plans=None, root=None, say=print):
    """Make the token for state if it has none, say what changed, and return its path.
    root is the per-user folder (user_folder() unless a hub was started with another).

    A token an older version kept in <state>/token is moved there, so existing links
    keep working, or else used where it is, with a warning (see _migrate). One copied
    from another state directory (fresh: a foreign server.json was found, or
    <state>/token.for names another directory) is deleted instead: it would also open
    the other hub."""
    old = os.path.join(state, "token")
    try:
        info = os.lstat(old)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise HubError("%s is a link or not a file; it is not followed out of the project. "
                       "Delete it and start again: the hub then keeps a new token outside "
                       "the project" % old)
    if info is not None:
        try:
            with _open_no_follow(old) as f:
                empty = not f.read().strip()
        except FileNotFoundError:  # another start moved it meanwhile
            info = empty = None
        if empty:
            raise HubError("%s is empty; delete it and start again" % old)
    # a token from before token.for existed has no record: it is adopted
    foreign = info is not None and (
        fresh or made_for(state, "token") not in (None, os.path.realpath(state)))
    folder, copied = _token_folder(state, plans, root or user_folder())
    path = os.path.join(folder, "token")
    if foreign:
        with contextlib.suppress(FileNotFoundError):
            os.remove(old)
        copied = True
    elif info is not None and not _migrate(old, path, info.st_nlink, say):
        return _keep(old)
    with contextlib.suppress(OSError):  # quietly: a record only means something beside a token
        os.remove(old + ".for")
    if copied:
        say(COPIED)
    _create(path)
    return path


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def _user_token(state):
    """The per-user token file for state, if state has a hub id of its own and the
    file is there. It makes nothing."""
    real = os.path.realpath(state)
    if made_for(state, "hub-id") != real:
        return None
    with contextlib.suppress(OSError, HubError):
        hid = _stored_id(state)
        if not hid:  # a record with no id: nothing per-user to find
            return None
        folder = os.path.join(user_folder(), hid)
        if (os.path.isfile(os.path.join(folder, "token"))
                and made_for(folder, "token") in (None, real)):
            return os.path.join(folder, "token")
    return None


def _old_token(state):
    """<state>/token, where an older version kept the token, if it is a plain file
    (never a link)."""
    old = os.path.join(state, "token")
    with contextlib.suppress(OSError):
        if stat.S_ISREG(os.lstat(old).st_mode):
            return old
    return None


def find_token(state):
    """The token file a start uses for state, or None. It makes nothing. <state>/token
    is there for a hub an older version started, or one whose token could not move."""
    return _user_token(state) or _old_token(state)


def read_token(state, path=None):
    """The token in path, by default the one a start uses for state; "" if there is none."""
    path = path or find_token(state)
    return _read(path) if path else ""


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
