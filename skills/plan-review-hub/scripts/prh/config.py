"""Settings: built-in defaults < config file < PLAN_HUB_* env vars < CLI flags.

CFG is one dict, shared by every module and only ever changed in place."""
import json
import locale
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # scripts/
REPO = os.path.dirname(HERE)  # the skill folder


def load_config():
    """Merge built-in defaults < config file < env vars. CLI flags applied later."""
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
        "PLAN_HUB_PORT":      ("port",      int),
        "PLAN_HUB_HOST":      ("host",      str),
        "PLAN_HUB_PLANS_DIR": ("plansDir",  str),
        "PLAN_HUB_SOURCE":    ("source",    str),
        "PLAN_HUB_THEME":     ("themePath", str),
        "PLAN_HUB_STATE_DIR": ("stateDir",  str),
        "PLAN_HUB_AUDITS_DIR":("auditsDir", str),
        "PLAN_HUB_TOKEN":     ("token",     str),
        "PLAN_HUB_TITLE":     ("title",     str),
    }
    for env_key, (cfg_key, cast) in env_map.items():
        v = os.environ.get(env_key)
        if v is not None:
            defaults[cfg_key] = cast(v)
    return defaults


def read_text(path, encoding=None):
    """A text file's contents, decoded strictly. Without an encoding: UTF-8, or for a
    file that is not, the locale's encoding, which older builds read every file
    with. For files people and agents write (config, plans, documents, audits,
    progress), so one that loaded before on Windows still does; the hub's own
    state is ASCII or UTF-8."""
    if encoding:
        with open(path, encoding=encoding) as f:
            return f.read()
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except UnicodeDecodeError:
        with open(path, encoding=locale.getpreferredencoding(False)) as f:
            return f.read()


CFG = load_config()


def _abs(path):
    """Resolve path relative to REPO if not absolute."""
    return path if os.path.isabs(path) else os.path.join(REPO, path)
