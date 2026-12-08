"""Settings: built-in defaults < config file < PLAN_HUB_* env vars < CLI flags.
The port is the one that must be parsed, so pick_port does that, once the winner is known.

CFG is one dict, shared by every module and only ever changed in place."""
import errno
import json
import locale
import os
import stat

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # scripts/
REPO = os.path.dirname(HERE)  # the skill folder


def load_config():
    """Merge built-in defaults < config file < env vars. CLI flags, and PLAN_HUB_PORT
    (see pick_port), are applied later."""
    defaults = {
        "port":      8770,
        "host":      None,  # serve.py picks one: see default_host
        "plansDir":  "plans",
        "source":    "auto",
        "themePath": "assets/themes/default.css",
        "stateDir":  ".planning-hub",
        "auditsDir": None,
        "token":     None,
        "title":     None,
    }
    cfg_path = os.path.join(REPO, "plan-review-hub.config.json")
    if os.path.isfile(cfg_path):
        try:
            file_cfg = json.loads(read_text(cfg_path))
            for k in defaults:
                if k in file_cfg and not str(k).startswith("_"):
                    defaults[k] = file_cfg[k]
        except Exception:
            pass
    # env var overrides
    env_map = {
        "PLAN_HUB_HOST":      "host",
        "PLAN_HUB_PLANS_DIR": "plansDir",
        "PLAN_HUB_SOURCE":    "source",
        "PLAN_HUB_THEME":     "themePath",
        "PLAN_HUB_STATE_DIR": "stateDir",
        "PLAN_HUB_AUDITS_DIR":"auditsDir",
        "PLAN_HUB_TOKEN":     "token",
        "PLAN_HUB_TITLE":     "title",
    }
    for env_key, cfg_key in env_map.items():
        v = os.environ.get(env_key)
        if v is not None:
            defaults[cfg_key] = v
    return defaults


def pick_port(flag, configured, lowest=0):
    """The port from the source that wins: a --port flag, then PLAN_HUB_PORT, then
    configured (the config file's, else the default). Only that value is parsed and
    checked: a bad one that loses does not matter, and a bad winner raises ValueError.
    Port 0 lets the system choose, where lowest allows it."""
    source, port = "--port", flag
    if port is None:
        port = os.environ.get("PLAN_HUB_PORT")
        if port is not None:
            source = "PLAN_HUB_PORT"
            try:
                port = int(port)
            except ValueError:
                pass  # refused below, as written
        else:
            source, port = "the config file's port", 8770 if configured is None else configured
    if isinstance(port, bool) or not isinstance(port, int) or not lowest <= port < 65536:
        raise ValueError("%s must be a whole number from %d to 65535, not %r" % (source, lowest, port))
    return port


def _regular_file(path, flags):
    """open()'s opener for read_text: the descriptor of a regular file, links
    followed as before. Anything else is refused once opened, with OSError, as an
    unreadable file is. O_NONBLOCK (not on Windows) makes a FIFO's open return at
    once instead of waiting for a writer. The descriptor is closed on any error."""
    fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_text(path, encoding=None):
    """A text file's contents, decoded strictly. Without an encoding: UTF-8, or for a
    file that is not, the locale's encoding, which older builds read every file
    with. For files people and agents write (config, plans, documents, audits,
    progress), so one that loaded before on Windows still does; the hub's own
    state is ASCII or UTF-8. Anything but a regular file raises OSError, and a
    FIFO's open returns at once instead of waiting for a writer (see _regular_file)."""
    if encoding:
        with open(path, encoding=encoding, opener=_regular_file) as f:
            return f.read()
    try:
        with open(path, encoding="utf-8", opener=_regular_file) as f:
            return f.read()
    except UnicodeDecodeError:
        with open(path, encoding=locale.getpreferredencoding(False), opener=_regular_file) as f:
            return f.read()


CFG = load_config()


def _abs(path):
    """Resolve path relative to REPO if not absolute."""
    return path if os.path.isabs(path) else os.path.join(REPO, path)
