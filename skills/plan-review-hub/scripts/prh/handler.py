"""HTTP: token auth, GET and POST routes, and file serving."""
import datetime
import html
import http.cookies
import http.server
import json
import os
import re
import urllib.parse

from .config import CFG, REPO
from .loader import (get_audit, get_research_doc, hub_plans_dir, hub_url, is_sub_hub_name,
                     leaf_plans, load_audits, load_plans, resolve_hub, scoped_key)
from .markdown import hub_asset_file
from .mockups import HUB_ASSET_TYPES, MOCK_TYPES, file_security_headers, resolve_mock_path
from .pages import render_audit, render_doc, render_index, render_plan
from .shell import load_theme_css
from .state import (_append_removed_event, append_annotation, apply_verdict_to_progress,
                    edit_annotation, feedback_file_path, get_feedback, load_annotations,
                    load_removed, new_anno_id, preserve_shared_feedback, remove_annotation)


# ─── token / cookie auth ───────────────────────────────────────────────────────

COOKIE_NAME = "prh_token"


def _check_auth(handler):
    """Return True if the request is authorised (or no token configured)."""
    tok = CFG.get("token")
    if not tok:
        return True
    # check cookie
    cookie_header = handler.headers.get("Cookie", "")
    if cookie_header:
        c = http.cookies.SimpleCookie(cookie_header)
        if COOKIE_NAME in c and c[COOKIE_NAME].value == tok:
            return True
    # check ?token= query param
    parsed = urllib.parse.urlparse(handler.path)
    params = urllib.parse.parse_qs(parsed.query)
    if params.get("token", [""])[0] == tok:
        return True
    return False


def _set_token_cookie(handler, tok):
    """Return a Set-Cookie header value for the token."""
    return f"{COOKIE_NAME}={tok}; Path=/; HttpOnly; SameSite=Strict"


def nested_feedback(plans, segments=(), seen=()):
    """{scoped key: feedback} for every leaf below this level's sub-hubs."""
    data = {}
    for p in plans:
        if not p.get("_is_hub"):
            if segments:
                key = scoped_key(segments, p["id"])
                data[key] = get_feedback(key)
            continue
        segs = resolve_hub(scoped_key(segments, p["id"]))
        if segs is None:
            continue
        real = os.path.realpath(hub_plans_dir(segs))
        if real not in seen:  # a symlink back to an ancestor would never end
            data.update(nested_feedback(load_plans(segs), segs, seen + (real,)))
    return data


def _to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


# ─── HTTP handler ──────────────────────────────────────────────────────────────

ASSET_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}


class HubHandler(http.server.BaseHTTPRequestHandler):

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _401(self):
        self._send(401, "401 Unauthorised — supply ?token=<secret>", "text/plain")

    def _404(self, msg="404 Not Found"):
        self._send(404, f"<div style='font-family:sans-serif;padding:40px'><h1>404</h1><p>{html.escape(msg)}</p><a href='/'>Back to hub</a></div>")

    def do_GET(self):
        # reload plans on every request so file changes are picked up without restart
        plans = load_plans()
        theme_css = load_theme_css()

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = urllib.parse.parse_qs(parsed.query)

        # auth gate
        if not _check_auth(self):
            return self._401()

        extra_headers = {}
        # set cookie if token param was supplied
        tok = CFG.get("token")
        if tok and params.get("token", [""])[0] == tok:
            extra_headers["Set-Cookie"] = _set_token_cookie(self, tok)

        if path in ("", "/"):
            return self._send(200, render_index(plans, theme_css), extra_headers=extra_headers)

        if path == "/healthz":
            return self._send(200, '{"status":"ok"}', "application/json", extra_headers=extra_headers)

        if path == "/feedback":
            # sub-hubs are not reviewable: a verdict left from before a plan became
            # a sub-hub must not be dispatched
            data = {p["id"]: get_feedback(p["id"]) for p in plans if not p.get("_is_hub")}
            data.update(nested_feedback(plans))
            return self._send(200, json.dumps(data, indent=2), "application/json", extra_headers=extra_headers)

        if path == "/audits":
            data = {a["id"]: a for a in load_audits()}
            return self._send(200, json.dumps(data, indent=2), "application/json", extra_headers=extra_headers)

        if path == "/anno-feedback":
            key = params.get("page", [""])[0]
            anns = [{
                "id": n["id"], "kind": n.get("kind", ""),
                "srckey": n.get("srckey", ""), "srclabel": n.get("srclabel", ""),
                "gstart": n.get("gstart"), "gend": n.get("gend"),
                "selection": n.get("selection", ""), "text": n.get("text", ""),
                "ts": n.get("ts", ""),
            } for n in load_annotations(key)]
            return self._send(200, json.dumps({"items": anns}), "application/json", extra_headers=extra_headers)

        if path == "/anno-removed":
            key = params.get("page", [""])[0]
            return self._send(200, json.dumps({"items": load_removed(key)}), "application/json", extra_headers=extra_headers)

        if path.startswith("/docs/"):
            did = path[len("/docs/"):].strip("/")
            doc = get_research_doc(did)
            if not doc:
                return self._404(f"Unknown research doc '{did}'")
            return self._send(200, render_doc(doc, theme_css), extra_headers=extra_headers)

        if path.startswith("/audit/"):
            aid = path[len("/audit/"):].strip("/")
            audit = get_audit(aid)
            if not audit:
                return self._404(f"Unknown audit '{aid}'")
            return self._send(200, render_audit(audit, theme_css), extra_headers=extra_headers)

        if path.startswith("/plan/"):
            pid = path[len("/plan/"):].strip("/")
            plan = leaf_plans(plans).get(pid)
            if not plan:
                # a root entry that is really a sub-hub belongs at its own level
                if is_sub_hub_name(plans, pid):
                    return self._redirect(hub_url((pid,)), extra_headers)
                return self._404(f"Unknown plan '{pid}'")
            return self._send(200, render_plan(plan, plans, theme_css), extra_headers=extra_headers)

        # ── nested hubs: /hub/<a>/<b> (level index) and /hub/<a>/<b>/plan/<leaf> ──
        if path.startswith("/hub/"):
            rest = path[len("/hub/"):]
            # split on the LAST '/plan/' so a leaf may itself be named 'plan'
            if "/plan/" in rest:
                hub_raw, leaf = rest.rsplit("/plan/", 1)
                segs = resolve_hub(hub_raw)
                leaf = leaf.strip("/")
                if segs is None:
                    return self._404(f"Unknown hub '{hub_raw}'")
                sub_plans = load_plans(segs)
                sub_plan = leaf_plans(sub_plans).get(leaf)
                if not sub_plan:
                    if is_sub_hub_name(sub_plans, leaf):
                        return self._redirect(hub_url(segs + (leaf,)), extra_headers)
                    return self._404(f"Unknown plan '{leaf}' in hub '{hub_raw}'")
                return self._send(200, render_plan(sub_plan, sub_plans, theme_css, segments=segs),
                                  extra_headers=extra_headers)
            segs = resolve_hub(rest)
            if segs is None:
                return self._404(f"Unknown hub '{rest}'")
            return self._send(200, render_index(load_plans(segs), theme_css, segments=segs),
                              extra_headers=extra_headers)

        # ── UI mockups: /mock/<scoped-plan-key>/-/<file inside the plan folder> ──
        if path.startswith("/mock/"):
            rest = urllib.parse.unquote(path[len("/mock/"):])
            if "/-/" not in rest:
                return self._404("Malformed mockup URL (expected /mock/<plan>/-/<file>)")
            key_raw, rel = rest.split("/-/", 1)
            hub_raw, sep, leaf = key_raw.rpartition("/")
            segs = resolve_hub(hub_raw) if sep else ()
            if segs is None or not leaf:
                return self._404(f"Unknown plan '{key_raw}'")
            plan = leaf_plans(load_plans(segs) if segs else plans).get(leaf)
            if not plan:
                return self._404(f"Unknown plan '{key_raw}'")
            full = resolve_mock_path(plan.get("_dir"), rel)
            if not full:
                return self._404(f"No mockup '{rel}' in plan '{key_raw}'")
            with open(full, "rb") as f:
                body = f.read()
            ext = os.path.splitext(full)[1].lower()
            return self._send(200, body, MOCK_TYPES[ext], file_security_headers(ext))

        if path.startswith("/assets/"):
            return self._serve_asset(path[len("/assets/"):], extra_headers)

        if path.startswith("/hub-assets/"):
            return self._serve_hub_asset(path[len("/hub-assets/"):], extra_headers)

        return self._404()

    def _redirect(self, location, extra_headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def _serve_asset(self, rel, extra_headers=None):
        # realpath containment: no "..", absolute path or symlink may leave assets/.
        # NUL, backslashes and drive colons are refused before they reach the filesystem.
        base = os.path.realpath(os.path.join(REPO, "assets"))
        rel = rel.lstrip("/")
        full = "" if re.search(r"[\x00\\:]", rel) else os.path.realpath(os.path.join(base, rel))
        if not full.startswith(base + os.sep) or not os.path.isfile(full):
            return self._send(404, "not found", "text/plain")
        ctype = ASSET_TYPES.get(os.path.splitext(full)[1], "application/octet-stream")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "max-age=3600")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _serve_hub_asset(self, rel, extra_headers=None):
        # image assets from <plansDir>/../assets only; realpath-contained, ext-whitelisted
        full = hub_asset_file(urllib.parse.unquote(rel))
        ext = os.path.splitext(full or "")[1].lower()
        if ext not in HUB_ASSET_TYPES:
            return self._send(404, "not found", "text/plain")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", HUB_ASSET_TYPES[ext])
        self.send_header("Cache-Control", "no-cache")
        for k, v in file_security_headers(ext).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")

        if not _check_auth(self):
            return self._401()

        # ── annotation / review layer endpoints (form-encoded) ──
        if path in ("/anno-feedback-add", "/anno-feedback-remove", "/anno-feedback-edit",
                    "/anno-removed-add", "/anno-removed-undo", "/anno-removed-edit"):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            form = urllib.parse.parse_qs(raw, keep_blank_values=True)
            f = lambda name: form.get(name, [""])[0]

            if path == "/anno-feedback-add":
                page = f("page").strip()
                selection = f("text")
                comment = f("comment").strip()
                if not comment and not selection.strip():
                    return self._send(400, json.dumps({"ok": False, "error": "empty feedback"}), "application/json")
                rec = {
                    "id": new_anno_id(),
                    "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "kind": "selection",
                    "srckey": f("srckey").strip(),
                    "srclabel": f("srclabel").strip(),
                    "selection": selection,
                    "text": comment,
                    "gstart": _to_int(f("gstart")),
                    "gend": _to_int(f("gend")),
                }
                append_annotation(page, rec)
                print(f"  [annotation] {len(comment)} chars")  # never log submitted fields: they can hold a pasted ?token= link
                return self._send(200, json.dumps({"ok": True, "id": rec["id"]}), "application/json")

            if path == "/anno-feedback-remove":
                page = f("page").strip()
                rid = f("id").strip()
                if not rid:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                removed = remove_annotation(page, rid)
                return self._send(200, json.dumps({"ok": removed > 0, "removed": removed}), "application/json")

            if path == "/anno-feedback-edit":
                page = f("page").strip()
                rid = f("id").strip()
                text = f("text")
                if not rid:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                edited = edit_annotation(page, rid, text)
                print(f"  [annotation-edit] {len(text)} chars")
                return self._send(200, json.dumps({"ok": edited > 0, "edited": edited}), "application/json")

            if path == "/anno-removed-add":
                page = f("page").strip()
                i = f("id").strip()
                text = f("text")
                if not i or not text.strip():
                    return self._send(400, json.dumps({"ok": False, "error": "missing id or text"}), "application/json")
                item = {
                    "id": i,
                    "srckey": f("srckey").strip(),
                    "srclabel": f("srclabel").strip(),
                    "text": text,
                    "gstart": _to_int(f("gstart")),
                    "gend": _to_int(f("gend")),
                    "reason": f("reason"),
                }
                ev = _append_removed_event(page, {"op": "add", **item})
                item["ts"] = ev["ts"]
                print(f"  [removed] {len(text)} chars")
                return self._send(200, json.dumps(item), "application/json")

            if path == "/anno-removed-undo":
                page = f("page").strip()
                i = f("id").strip()
                if not i:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                ev = _append_removed_event(page, {"op": "remove", "id": i})
                return self._send(200, json.dumps({"ok": ev is not None}), "application/json")

            if path == "/anno-removed-edit":
                page = f("page").strip()
                i = f("id").strip()
                if not i:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                ev = _append_removed_event(page, {"op": "edit", "id": i, "reason": f("reason")})
                print("  [removed-edit]")
                return self._send(200, json.dumps({"ok": ev is not None}), "application/json")

        if path != "/submit":
            return self._send(404, json.dumps({"ok": False, "error": "not found"}), "application/json")

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        status = 400
        try:
            data = json.loads(raw)
            pid = data.get("planId")
            if not pid:
                raise ValueError("missing planId")
            # validate plan exists. planId may be a scoped key ('sub/leaf') for a
            # plan inside a nested hub; a bare id resolves against the root hub.
            hub_raw, sep, leaf = str(pid).rpartition("/")
            segs = resolve_hub(hub_raw) if sep else ()
            if segs is None:
                status = 404
                raise ValueError(f"unknown hub for planId '{pid}'")
            if leaf not in leaf_plans(load_plans(segs)):
                raise ValueError(f"unknown planId '{pid}'")
            notes = data.get("decisionNotes")
            if notes is not None and not (isinstance(notes, dict)
                                          and all(isinstance(v, str) for v in notes.values())):
                raise ValueError("decisionNotes must map strings to strings")
        except Exception as e:
            return self._send(status, json.dumps({"ok": False, "error": str(e)}), "application/json")

        preserve_shared_feedback(pid)
        out_path = feedback_file_path(pid)
        with open(out_path, "w") as f:
            json.dump(data, f, indent=2)
        # Keep hub index badge in sync: progress.json is what the badge prefers
        # once any entry exists (e.g. agent-seeded not_started). Mirror verdict now.
        apply_verdict_to_progress(pid, data.get("verdict"))
        print(f"  [feedback] {pid}")
        return self._send(200, json.dumps({"ok": True, "planId": pid}), "application/json")

    # Query strings can carry ?token=, so none reaches the log. log_request strips
    # self.requestline too: Python 3.15 formats the request line from it.
    def log_request(self, code="-", size="-"):
        self.requestline = re.sub(r"\?\S*", "", self.requestline)
        super().log_request(code, size)

    def log_message(self, fmt, *args):
        msg = re.sub(r"\?\S*", "", fmt % args)  # error messages quote the request
        if "GET /assets" not in msg and "GET /healthz" not in msg:
            super().log_message("%s", msg)
