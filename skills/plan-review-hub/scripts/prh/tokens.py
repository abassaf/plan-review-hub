"""The hub's token file: one format, one generator, for serve.py, hubctl and prh.state."""
import os
import secrets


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
    """Record that <state>/<name> belongs to this state directory (see made_for)."""
    with open(os.path.join(state, name + ".for"), "w", encoding="utf-8", newline="") as f:
        f.write(os.path.realpath(state) + "\n")


def ensure_token(state, fresh=False):
    """Create <state>/token (0600) if missing. A token copied from another state
    directory would also open that hub, so it is replaced: when fresh (a foreign
    server.json was found) or when <state>/token.for names another directory.
    Returns True if an existing token was replaced."""
    path = os.path.join(state, "token")
    # a token from before token.for existed has no record: adopt it
    fresh = fresh or made_for(state, "token") not in (None, os.path.realpath(state))
    replaced = fresh and os.path.exists(path)
    if replaced:
        os.remove(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        os.chmod(path, 0o600)
        if not read_token(state).strip():
            raise HubError("%s is empty; delete it and start again" % path)
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18) + "\n")
        os.chmod(path, 0o600)
    mark_made_for(state, "token")
    return replaced
