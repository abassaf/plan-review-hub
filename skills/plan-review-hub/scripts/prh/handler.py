"""HTTP: token auth, GET and POST routes, and file serving."""
import datetime
import functools
import gzip
import hashlib
import hmac
import html
import http.server
import json
import os
import re
import socket
import socketserver
import sys
import time
import urllib.parse

from . import VERSION, cookie_value
from .cite import annotation_anchor, validate_review
from .config import CFG, REPO
from .loader import (find_plan, hub_plans_dir, hub_url, leaf_plans, load_audits, load_plans,
                     load_research_docs, plan_for_version, plan_version, resolve_hub, scoped_key)
from .hub_assets import HUB_ASSET_TYPES, read_hub_asset
from .markdown import UnreadableDocument
from .mockups import MOCK_TYPES, file_security_headers, resolve_mock_path
from .pages import render_audit, render_doc, render_index, render_plan
from .review import review_status, valid_commit, valid_revision
from .shell import crumbs, load_theme_css, page_shell
from .state import (UnreadableReview, _append_removed_event, _shallow, append_annotation,
                    edit_annotation, get_feedback, hub_id, load_annotations, load_removed,
                    new_anno_id, remove_annotation, save_feedback)
from .styleguide import render_styleguide


# ─── token / cookie auth ───────────────────────────────────────────────────────

COOKIE_NAME = "prh_token"
STARTED = time.monotonic()


def _same_token(given, tok):
    return hmac.compare_digest(given.encode("utf-8"), tok.encode("utf-8"))


def _is_token_field(field):
    """Auth and the redirect read a query one way: fields split on "&" only.
    parse_qs on Python 3.9.0 and 3.9.1 also splits on ";"."""
    return urllib.parse.unquote_plus(field.partition("=")[0]) == "token"


def _query_authorised(handler, tok):
    # the first token field decides, even when it is blank
    for field in urllib.parse.urlsplit(handler.path).query.split("&"):
        if _is_token_field(field):
            return _same_token(urllib.parse.unquote_plus(field.partition("=")[2]), tok)
    return False


def _cookie_authorised(handler, tok):
    # split by hand: SimpleCookie drops every cookie after one it cannot parse,
    # and other apps on the same host name share the Cookie header
    if not handler.headers:  # a header-less HTTP/0.9 request gets a plain empty dict
        return False
    for header in handler.headers.get_all("Cookie", []):
        for pair in header.split(";"):
            name, _, value = pair.strip().partition("=")
            if len(value) > 1 and value[0] == value[-1] == '"':
                value = value[1:-1]
            if name == COOKIE_NAME and (_same_token(value, tok)
                                        or _same_token(urllib.parse.unquote(value), tok)):
                return True
    return False


def _check_auth(handler):
    """Return True if the request is authorised (or no token configured)."""
    tok = CFG.get("token")
    return not tok or _cookie_authorised(handler, tok) or _query_authorised(handler, tok)


def _token_cookie(handler, tok):
    """Return a Set-Cookie header value for the token."""
    cookie = (f"{COOKIE_NAME}={cookie_value(tok)}; Path=/; HttpOnly; SameSite=Strict; "
              "Max-Age=7776000")  # 90 days: it outlasts the browser, not a new token
    proto = handler.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    return cookie + "; Secure" if proto == "https" else cookie


def _without_token(target):
    """The request target minus ?token=, always as a path on this host."""
    parts = urllib.parse.urlsplit(target)
    query = "&".join(f for f in parts.query.split("&") if not _is_token_field(f))
    # "//host" and "/\\host" would send the browser to another site
    path = "/" + parts.path.lstrip("/\\")
    return path + ("?" + query if query else "")


def nested_feedback(plans, segments=(), seen=()):
    """{scoped key: feedback} for every leaf below this level's sub-hubs."""
    data = {}
    for p in plans:
        if not p.get("_is_hub"):
            if segments:
                key = scoped_key(segments, p["id"])
                data[key] = plan_feedback(p, key)
            continue
        segs = resolve_hub(scoped_key(segments, p["id"]))
        if segs is None:
            continue
        real = os.path.realpath(hub_plans_dir(segs))
        if real not in seen:  # a symlink back to an ancestor would never end
            data.update(nested_feedback(load_plans(segs), segs, seen + (real,)))
    return data


def plan_feedback(plan, key):
    saved = get_feedback(key)
    return dict(saved, **review_status(plan, saved)) if saved is not None else None


def _json_text(data, **kw):
    """data as JSON. A hand-edited state file can hold NaN, Infinity or a number too
    big for a float (1e400), which Python reads as infinity; JSON.parse refuses all
    three, so each goes out as null."""
    try:
        return json.dumps(data, allow_nan=False, **kw)
    except ValueError:
        return json.dumps(json.loads(json.dumps(data), parse_constant=lambda _: None), **kw)


def _to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


# ─── HTTP handler ──────────────────────────────────────────────────────────────

ASSET_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
TEXT_TYPES = ("text/", "application/json", "image/svg+xml")  # worth compressing
REVALIDATE = "private, no-cache"  # kept by the browser, checked against the ETag each time
IMMUTABLE = "private, max-age=31536000, immutable"


OTHER_HUB = {"ok": False, "error": "this page is from a different hub"}
ANNOTATION_POSTS = ("/anno-feedback-add", "/anno-feedback-remove", "/anno-feedback-edit",
                    "/anno-removed-add", "/anno-removed-undo", "/anno-removed-edit")
# a retried add whose first try was saved, and whose note or cut was deleted since:
# the browser drops it, rather than showing it as saved
GONE_ADD = {"deleted": True}


class _NotSaved(Exception):
    """An annotation write's state call failed. Raised before any reply is written."""


def _stored(call, *args):
    """call(*args), a state call of an annotation write. Any OSError, a TimeoutError
    from a network-mounted state folder included, becomes _NotSaved: the stock 500,
    with no traceback to print a file name made from the page. Reading the request
    and writing the reply stay outside, so their errors are never taken for it."""
    try:
        return call(*args)
    except OSError:
        raise _NotSaved() from None


def _accepts_gzip(header):
    """True when an Accept-Encoding header allows gzip (q=0 refuses it)."""
    for part in header.split(","):
        name, _, params = part.partition(";")
        if name.strip().lower() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(\.0*)?\s*", params)
    return False


def _gzipped(body):
    """body gzipped. A page fetched again unchanged, as each open tab does, costs a
    lookup instead of compressing it again. A body over 1 MiB (a mockup, or a review
    page with a large plain diff) is not kept, and is packed at level 1: level 6
    takes four to ten times as long on one, which a reply can't wait for, to send
    it a fifth to two fifths smaller."""
    return _gzipped_page(body) if len(body) <= 1 << 20 else gzip.compress(body, 1)


@functools.lru_cache(maxsize=32)  # 32 MiB of pages at most, and what they compress to
def _gzipped_page(body):
    return gzip.compress(body, 6)


class HubServer(http.server.ThreadingHTTPServer):
    """One daemon thread per connection, so a stalled client only holds up itself."""
    # Python 3.9 listens with a backlog of 5, and macOS resets connections past it:
    # a browser opens up to six at once. 3.11 and later use 128.
    request_queue_size = 128

    def server_bind(self):
        # HTTPServer's own also asks socket.getfqdn() for server_name, which only CGI
        # reads. With slow DNS that holds up start-up (35 s on GitHub's macOS runners).
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        # a phone dropping its connection is routine, not worth a traceback
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class HubHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: every reply states its length
    timeout = 30                   # seconds a connection may sit without progress
    disable_nagle_algorithm = True  # headers and body are two writes

    def parse_request(self):
        if not super().parse_request():
            return False
        # A body nobody reads would be parsed, and logged, as the next request on
        # this connection, so it only stays open once _read_body has all of it.
        self._reusable = not self.close_connection
        if self.headers.get("Content-Length", "0").strip() != "0" or "Transfer-Encoding" in self.headers:
            self.close_connection = True
        return True

    def _read_body(self):
        """The whole request body, or None if it did not all arrive."""
        declared = self.headers.get("Content-Length", "0").strip()
        if not re.fullmatch(r"[0-9]{1,9}", declared) or "Transfer-Encoding" in self.headers:
            return None
        try:
            raw = self.rfile.read(int(declared))
        except socket.timeout:  # stalled past the timeout: 408, and the connection closes
            return None
        if len(raw) != int(declared):
            return None
        self.close_connection = not self._reusable
        return raw

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra_headers=None,
              cache="no-store"):
        """Every reply with a body. Text is gzipped for a client that accepts it, and
        a cacheable 200 carries an ETag that a later request can answer with a 304.
        No body holds the hub token (it only travels in the Set-Cookie header), so
        compression cannot leak it."""
        if isinstance(body, str):
            try:
                body = body.encode("utf-8")
            except UnicodeEncodeError:  # a lone surrogate, say "\ud800" in a plan's JSON
                body = re.sub("[\ud800-\udfff]", "\ufffd", body).encode("utf-8")
        headers = {"Content-Type": ctype, "Cache-Control": cache}
        headers.update(extra_headers or {})
        text = ctype.startswith(TEXT_TYPES)
        if text:
            headers["Vary"] = "Accept-Encoding"
        if code == 200 and cache != "no-store":
            tag = '"%s"' % hashlib.sha1(body).hexdigest()[:20]
            headers["ETag"] = "W/" + tag  # weak: the same tag covers plain and gzip
            match = self.headers.get("If-None-Match", "")
            if match.strip() == "*" or tag in re.findall(r'"[^"]*"', match):
                code, body = 304, None
        if body is not None:
            if text and _accepts_gzip(self.headers.get("Accept-Encoding", "")):
                body = _gzipped(body)
                headers["Content-Encoding"] = "gzip"
            headers["Content-Length"] = str(len(body))
        if self.close_connection:
            headers["Connection"] = "close"
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        # in pieces, so the timeout limits a stall rather than a whole slow download
        for i in range(0, len(body or b""), 65536):
            self.wfile.write(body[i:i + 65536])

    def _json(self, code, data):
        self._send(code, _json_text(data), "application/json")

    def _changed(self, ok, **reply):
        """The reply to a change of an existing note or cut."""
        if not ok:
            reply["error"] = "it is gone, perhaps removed in another tab"
        return self._json(200, dict(reply, ok=ok))

    def _page(self, body):
        self._send(200, body, cache=REVALIDATE)

    def _401(self):
        # A SameSite=Strict cookie is withheld while a link from another site is
        # being followed, redirect included; the same-page link then sends it.
        self._send(401, "<!doctype html><meta name='viewport' content='width=device-width'>"
                        "<title>401 Unauthorised</title>"
                        "<p>401 Unauthorised — supply ?token=&lt;secret&gt;</p>"
                        "<p>Followed a token link from another page? <a href=''>Continue to the hub</a></p>")

    def _404(self, msg="404 Not Found"):
        # only reached past the auth gate, so the page may link the hub's assets
        body = ("<main id='main' class='page'><div class='empty-state'><h1 class='page-title'>404</h1>"
                f"<p>{html.escape(msg)}</p><p><a class='btn btn-outline' href='/'>Back to hub</a></p></div></main>")
        self._send(404, page_shell("404 Not Found", crumbs(("Hub", "/"), ("Not found", None)), body, load_theme_css()))

    def do_HEAD(self):  # GET's headers, auth included, without the body (_send)
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = urllib.parse.parse_qs(parsed.query)

        # auth gate. A valid ?token= becomes a cookie, and the browser is sent to
        # the same URL without it, so it leaves the address bar and history.
        tok = CFG.get("token")
        if tok and _query_authorised(self, tok):
            return self._redirect(_without_token(self.path), {
                "Set-Cookie": _token_cookie(self, tok), "Cache-Control": "no-store"})
        authed = _check_auth(self)
        if path == "/healthz":  # the one public route
            status = {"status": "ok"}
            if tok and authed:  # with no token configured, nobody has proved anything
                status.update(version=VERSION, uptime=int(time.monotonic() - STARTED),
                              plans=len(leaf_plans(load_plans())))
            return self._send(200, json.dumps(status, separators=(",", ":")), "application/json")
        if not authed:
            return self._401()
        self._route(path, params)

    def _route(self, path, params):
        # Each route reads what it shows from disk, so file changes show without a
        # restart; a route reads only that, so the version poll and assets skip the plans.
        if path in ("", "/"):
            return self._page(render_index(load_plans(), load_theme_css()))

        if path == "/_styleguide":  # behind the auth gate, like every page
            return self._page(render_styleguide(load_theme_css()))

        if path == "/version":
            failed = False
            try:
                plan = plan_for_version(params.get("plan", [""])[0])
                version = plan_version(plan) if plan else None
            except OSError:  # an unreadable plans folder, say
                failed = True
            if failed:  # replied to out here, as for /docs/
                return self._json(500, {"ok": False, "error": "could not read the plans"})
            if not version:
                return self._json(404, {"ok": False, "error": "unknown plan"})
            return self._json(200, {"version": version})

        if path == "/feedback":
            # sub-hubs are not reviewable: a verdict left from before a plan became
            # a sub-hub must not be dispatched
            plans = load_plans()
            data = {p["id"]: plan_feedback(p, p["id"]) for p in plans if not p.get("_is_hub")}
            data.update(nested_feedback(plans))
            return self._send(200, _json_text(data, indent=2), "application/json")

        if path == "/audits":
            data = {a["id"]: a for a in load_audits()}
            return self._send(200, _json_text(data, indent=2), "application/json")

        if path == "/anno-feedback":
            key = params.get("page", [""])[0]
            anns = [{
                "id": n["id"], "kind": n.get("kind", ""),
                "srckey": n.get("srckey", ""), "srclabel": n.get("srclabel", ""),
                "gstart": n.get("gstart"), "gend": n.get("gend"),
                "selection": n.get("selection", ""), "text": n.get("text", ""),
                "ts": n.get("ts", ""),
                **({"anchor": n["anchor"]} if "anchor" in n else {}),
            } for n in load_annotations(key)]
            return self._json(200, {"items": anns})

        if path == "/anno-removed":
            return self._json(200, {"items": load_removed(params.get("page", [""])[0])})

        if path.startswith("/docs/"):
            did = path[len("/docs/"):].strip("/")
            doc = next((d for d in load_research_docs() if d["id"] == did), None)
            if not doc:
                return self._404(f"Unknown research doc '{did}'")
            theme_css = load_theme_css()
            failed = None
            try:
                page = render_doc(doc, theme_css)
            except UnreadableDocument:  # gone, not a regular file or undecodable since it was listed
                failed = 404
            except OSError:  # building the page around it: the default traceback would print a path
                failed = 500
            # replied to out here: in an except, a failed write would log what it caught, paths and all
            if failed == 404:
                return self._404(f"Unknown research doc '{did}'")
            if failed:
                print("  [docs] could not render")
                return self._send(500, "500 Internal Server Error", "text/plain")
            return self._page(page)

        if path.startswith("/audit/"):
            aid = path[len("/audit/"):].strip("/")
            audit = next((a for a in load_audits() if a["id"] == aid), None)
            if not audit:
                return self._404(f"Unknown audit '{aid}'")
            return self._page(render_audit(audit, load_theme_css()))

        if path.startswith("/plan/"):
            return self._leaf((), path[len("/plan/"):].strip("/"))

        # ── nested hubs: /hub/<a>/<b> (level index) and /hub/<a>/<b>/plan/<leaf> ──
        if path.startswith("/hub/"):
            rest = path[len("/hub/"):]
            # split on the LAST '/plan/' so a leaf may itself be named 'plan'
            if "/plan/" in rest:
                hub_raw, leaf = rest.rsplit("/plan/", 1)
                segs = resolve_hub(hub_raw)
                if segs is None:
                    return self._404(f"Unknown hub '{hub_raw}'")
                return self._leaf(segs, leaf.strip("/"), f" in hub '{hub_raw}'")
            segs = resolve_hub(rest)
            if segs is None:
                return self._404(f"Unknown hub '{rest}'")
            return self._page(render_index(load_plans(segs), load_theme_css(), segments=segs))

        # ── UI mockups: /mock/<scoped-plan-key>/-/<file inside the plan folder> ──
        if path.startswith("/mock/"):
            rest = urllib.parse.unquote(path[len("/mock/"):])
            if "/-/" not in rest:
                return self._404("Malformed mockup URL (expected /mock/<plan>/-/<file>)")
            key_raw, rel = rest.split("/-/", 1)
            plan = find_plan(key_raw)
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
            return self._serve_asset(path[len("/assets/"):], params.get("v", [""])[0])

        if path.startswith("/hub-assets/"):
            return self._serve_hub_asset(path[len("/hub-assets/"):])

        return self._404()

    def _leaf(self, segs, leaf, where=""):
        """A leaf plan's page at hub level segs; a sub-hub's name redirects to its level."""
        plans = load_plans(segs)
        plan = leaf_plans(plans).get(leaf)
        if plan:
            return self._page(render_plan(plan, plans, load_theme_css(), segments=segs))
        # a level's entry that is really a sub-hub belongs at its own level
        if any(p.get("_is_hub") and p["id"] == leaf for p in plans):
            return self._redirect(hub_url(segs + (leaf,)))
        return self._404(f"Unknown plan '{leaf}'{where}")

    def _redirect(self, location, extra_headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if self.close_connection:
            self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def _serve_asset(self, rel, version):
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
        # cache for good only under the URL that names these exact bytes (asset_url)
        current = version == hashlib.sha1(body).hexdigest()[:8]
        self._send(200, body, ctype, cache=IMMUTABLE if current else REVALIDATE)

    def _serve_hub_asset(self, rel):
        # image assets from <plansDir>/../assets only; realpath-contained, ext-whitelisted
        found = read_hub_asset(urllib.parse.unquote(rel))
        if not found:
            return self._send(404, "not found", "text/plain")
        ext, body = found
        self._send(200, body, HUB_ASSET_TYPES[ext], file_security_headers(ext), cache=REVALIDATE)

    def do_POST(self):
        try:
            return self._post()
        except _NotSaved:  # as /submit, and the browser does not take the hub for unreachable
            print("  [annotation] could not save")
            return self._json(500, {"ok": False, "error": "could not save"})

    def _post(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")

        if not _check_auth(self):
            return self._401()

        # ── annotation / review layer endpoints (form-encoded) ──
        if path in ANNOTATION_POSTS:
            raw = self._read_body()
            if raw is None:  # never save half a note; the reviewer can send it again
                return self._json(408, {"ok": False, "error": "incomplete request body"})
            form = urllib.parse.parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            f = lambda name: form.get(name, [""])[0]
            # a page always sends its hub id, so an empty one is refused as another hub's is;
            # a client that names no hub (curl, an agent) is not a page of any hub
            if form.get("hub", [None])[0] not in (None, _stored(hub_id)):
                return self._json(409, OTHER_HUB)
            page, rid, cid = f("page").strip(), f("id").strip(), f("cid")
            if path == "/anno-removed-add" and not (rid and f("text").strip()):
                return self._json(400, {"ok": False, "error": "missing id or text"})
            if path not in ("/anno-feedback-add", "/anno-removed-add") and not rid:
                return self._json(400, {"ok": False, "error": "missing id"})

            if path == "/anno-feedback-add":
                selection = f("text")
                comment = f("comment").strip()
                if not comment and not selection.strip():
                    return self._json(400, {"ok": False, "error": "empty feedback"})
                rec = {
                    # a browser that sends a client id names the note, so it can show
                    # it before this reply arrives, and Retry is applied once
                    "id": f"fb_{cid}" if re.fullmatch(r"[0-9a-f]{24}", cid) else new_anno_id(),
                    "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "kind": "selection",
                    "srckey": f("srckey").strip(),
                    "srclabel": f("srclabel").strip(),
                    "selection": selection,
                    "text": comment,
                    "gstart": _to_int(f("gstart")),
                    "gend": _to_int(f("gend")),
                    **annotation_anchor(f("anchor")),
                }
                saved = _stored(append_annotation, page, rec, cid)
                if saved is None:  # its page would not show it: nothing was written
                    raise _NotSaved()
                print(f"  [annotation] {len(comment)} chars")  # never log submitted fields: they can hold a pasted ?token= link
                # a retried add whose note was deleted since: settled, but not saved
                result = {"ok": True, "id": saved["id"]}
                if saved.get("deleted"):
                    result.update(GONE_ADD)
                elif "anchor" in saved:
                    result["anchor"] = saved["anchor"]
                return self._json(200, result)

            if path == "/anno-feedback-remove":
                removed = _stored(remove_annotation, page, rid)  # None: another page's note
                return self._changed(removed is not None, removed=removed or 0)

            if path == "/anno-feedback-edit":
                text = f("text")
                edited = _stored(edit_annotation, page, rid, text, cid)
                print(f"  [annotation-edit] {len(text)} chars")
                return self._changed(edited > 0, edited=edited)

            if path == "/anno-removed-add":
                text = f("text")
                item = {
                    "id": rid,
                    "srckey": f("srckey").strip(),
                    "srclabel": f("srclabel").strip(),
                    "text": text,
                    "gstart": _to_int(f("gstart")),
                    "gend": _to_int(f("gend")),
                    "reason": f("reason"),
                }
                ev = _stored(_append_removed_event, page, {"op": "add", **item, "cid": cid, **annotation_anchor(f("anchor"))})
                if ev is None:  # its page would not show it: nothing was written
                    raise _NotSaved()
                live = any(c["id"] == ev["id"] for c in _stored(load_removed, page))  # not when undone since
                print(f"  [removed] {len(text)} chars")
                result = {k: ev.get(k, v) for k, v in item.items()}
                result["ts"] = ev.get("ts", "")
                if not live:
                    result.update(GONE_ADD)
                elif "anchor" in ev:
                    result["anchor"] = ev["anchor"]
                return self._json(200, result)

            if path == "/anno-removed-undo":
                ev = _stored(_append_removed_event, page, {"op": "remove", "id": rid, "cid": cid})
                return self._changed(ev is not None)

            # /anno-removed-edit
            ev = _stored(_append_removed_event, page, {"op": "edit", "id": rid, "reason": f("reason"), "cid": cid})
            print("  [removed-edit]")
            return self._changed(ev is not None)

        if path != "/submit":
            return self._json(404, {"ok": False, "error": "not found"})

        raw = self._read_body()
        if raw is None:
            return self._json(408, {"ok": False, "error": "incomplete request body"})
        # Each except below only notes the reply, sent after its try: in the except, a
        # failed write would log what was caught, with its paths or submitted fields.
        status, refused = 400, None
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
            plan = leaf_plans(load_plans(segs)).get(leaf)
            if plan is None:
                raise ValueError(f"unknown planId '{pid}'")
            shown = data.get("reviewGeneration")
            if "reviewGeneration" in data and not valid_revision(shown):
                raise ValueError("reviewGeneration must be a review generation or commit id")
            for field in ("reviewHeadSha", "reviewBaseSha"):
                if field in data and not valid_commit(data[field]):
                    raise ValueError(f"{field} must be a full commit id")
            notes = data.get("decisionNotes")
            if notes is not None and not (isinstance(notes, dict)
                                          and all(isinstance(v, str) for v in notes.values())):
                raise ValueError("decisionNotes must map strings to strings")
            if not _shallow(data):  # get_feedback could not read it back
                raise ValueError("the review is nested too deep")
            validate_review(data, {d["id"] for d in plan.get("decisions", ())})
            # sent by the plan page, and not part of the saved review
            hub, rev = data.pop("hub", ""), data.pop("rev", None)
        except Exception as e:
            refused = str(e)
        if refused is not None:
            return self._json(status, {"ok": False, "error": refused})
        failed = None
        try:
            ours = hub in ("", hub_id())  # reads, and may write, <state>/hub-id
            if ours:
                saved, rev = save_feedback(pid, data, rev)
        except UnreadableReview:  # replacing it would lose a review nobody has seen
            failed = "could not read the saved review"
        except ValueError as e:
            return self._json(400, {"ok": False, "error": str(e)})
        except OSError:  # the default traceback would print a path named after the plan
            failed = "could not save"
        if failed:
            print(f"  [feedback] {failed}")
            return self._json(500, {"ok": False, "error": failed})
        if not ours:
            return self._json(409, OTHER_HUB)
        if not saved:  # rev is the stored review's: a resubmit that sends it replaces it
            return self._json(409, {"ok": False, "rev": rev, "error": "a newer review of this "
                                    "plan has been saved since this page loaded"})
        print("  [feedback] saved")  # no planId: the log keeps no submitted field
        return self._json(200, {"ok": True, "planId": pid, "rev": rev, **review_status(plan, data)})

    def send_error(self, code, message=None, explain=None):
        # The stdlib's parser errors quote the request line, ?token= and all, in the
        # reason, body and log. Only the stock text for the status goes out.
        self.requestline = ""
        if self.request_version == "HTTP/0.9":
            # the parser can fail before it reads the version; still send a status line
            # and headers (Connection: close, Referrer-Policy) rather than a bare body
            self.request_version = "HTTP/1.0"
        super().send_error(code)

    def end_headers(self):
        # every response, errors included: a link out of a plan must not leak the URL
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    # Query strings can carry ?token=, so none reaches the log. log_request strips
    # self.requestline too: Python 3.15 formats the request line from it.
    def log_request(self, code="-", size="-"):
        self.requestline = re.sub(r"\?\S*", "", self.requestline)
        super().log_request(code, size)

    def log_message(self, fmt, *args):
        msg = re.sub(r"\?\S*", "", fmt % args)  # error messages quote the request
        # routine traffic stays out: asset and health checks, the 5-second version
        # poll, and idle keep-alive connections reaching the timeout
        quiet = ("GET /assets", "GET /healthz", "GET /version", "Request timed out")
        if not any(q in msg for q in quiet):
            super().log_message("%s", msg)
