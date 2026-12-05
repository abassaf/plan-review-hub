#!/usr/bin/env python3
"""
plan-review-hub — Python stdlib server (zero dependencies beyond Python 3.9+).

Serves a styled LAN hub for reviewing and approving multi-step work plans,
collecting structured feedback, and tracking implementation progress.

GET  /                  hub index (all plans + status)
GET  /plan/<id>         single plan page (summary + docs + feedback form)
GET  /mock/<plan>/-/<f> UI mockup file from that plan's folder (sandboxed iframe)
GET  /assets/<path>     theme CSS and any other static assets
GET  /feedback          JSON dump of all collected feedback
GET  /healthz           200 {"status":"ok"}
GET  /version?plan=<id> {"version":...}, which changes when the plan folder does
POST /submit            write feedback JSON + mirror verdict into progress.json; returns {"ok":true}

Usage:
  python3 scripts/serve.py [--port 8770] [--host H | --lan]
             [--plans plans] [--source auto|generic|openspec]
             [--theme assets/themes/default.css]
             [--state .planning-hub] [--token auto|SECRET | --token-file PATH]

With a token, /healthz is the only public route; authorised requests to it also get
the version, uptime and plan count.
--token auto keeps a generated token in <state>/token. The hub listens on
127.0.0.1 unless a token is set or --lan is passed; --host or PLAN_HUB_HOST wins.
To keep it running after this shell exits, start it with scripts/hubctl.py.

Environment variables override config file; CLI flags override env vars.

This file is the entry point; the server itself is the package in scripts/prh/.
"""
import argparse
import os
import socket
import sys
import urllib.parse

# The package sits next to this file. Put that folder on the path first, so
# serve.py also works when it is loaded by file path (test_hub.py does).
_SCRIPTS = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import hubctl  # its token file functions: one format, one generator
# CFG is the package's own dict. The other names that main() does not use are
# re-exported for code that imports this file, such as test_hub.py.
from prh.config import CFG, HERE, REPO, _abs, load_config
from prh.handler import HubHandler, HubServer
from prh.loader import hub_url, load_audits, load_plans, plan_url, resolve_hub
from prh.markdown import inline_md, md_to_html, sanitise_html, sanitise_svg
from prh.pages import render_audit, render_doc, render_index, render_plan
from prh.state import (_append_removed_event, annotation_path, apply_verdict_to_progress,
                       edit_annotation, feedback_dir, feedback_file_path, get_feedback,
                       get_progress, load_annotations, load_removed, preserve_shared_feedback,
                       remove_annotation, removed_path, review_rev, state_dir, write_progress)


def local_ips():
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
    except Exception:
        pass
    if not ips:
        ips.append("127.0.0.1")
    return ips


def default_host(host, token, lan):
    """An explicit host wins; otherwise loopback unless a token or --lan."""
    return host or ("0.0.0.0" if token or lan else "127.0.0.1")


def access_note(bound):
    """What the startup message says about who can reach a hub without a token."""
    if bound.startswith("127."):
        return ("  access: this machine only. For LAN access restart with --token auto (recommended)\n"
                "          or --lan (no token); a --host or PLAN_HUB_HOST setting wins over both.")
    return (f"  WARNING: no token, and listening beyond this machine ({bound}): anyone who can\n"
            "           reach it can read the plans and change reviews. Use --token auto.")


# ─── CLI ───────────────────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(description="plan-review-hub server (Python)")
    p.add_argument("--port",   type=int, default=None)
    p.add_argument("--host",   default=None)
    p.add_argument("--plans",  dest="plansDir", default=None)
    p.add_argument("--source", choices=["auto", "generic", "openspec"], default=None)
    p.add_argument("--theme",  dest="themePath", default=None)
    p.add_argument("--state",  dest="stateDir", default=None)
    p.add_argument("--audits", dest="auditsDir", default=None)
    p.add_argument("--lan",    action="store_true", help="listen on all interfaces, even without a token")
    token = p.add_mutually_exclusive_group()
    token.add_argument("--token", default=None, help="secret, or 'auto' to keep one in <state>/token")
    token.add_argument("--token-file", dest="tokenFile", help="read the token from this file")
    p.add_argument("--title",  default=None)
    return p.parse_args()


def main():
    args = parse_args()
    # CLI flags override everything
    for attr, key in [("port","port"),("host","host"),("plansDir","plansDir"),
                      ("source","source"),("themePath","themePath"),
                      ("stateDir","stateDir"),("auditsDir","auditsDir"),("token","token"),
                      ("title","title")]:
        v = getattr(args, attr)
        if v is not None:
            CFG[key] = v

    token_kept = None
    try:
        if args.tokenFile is not None:  # even an empty path must not fall through
            CFG["token"] = hubctl.token_from_file(args.tokenFile)
        elif CFG.get("token") == "auto":
            os.makedirs(state_dir(), exist_ok=True)
            if hubctl.ensure_token(state_dir()):
                print("note: new token for this copied state directory (the old one opens the original hub)")
            token_kept = os.path.join(state_dir(), "token")
            CFG["token"] = hubctl.token_from_file(token_kept)
    except (hubctl.HubError, OSError) as exc:
        sys.exit(f"plan-review-hub: {exc}")

    host = default_host(CFG["host"], CFG.get("token"), args.lan)
    port = CFG["port"]

    # ensure state dir
    os.makedirs(state_dir(), exist_ok=True)
    hubctl.keep_out_of_git(state_dir())
    os.makedirs(feedback_dir(), exist_ok=True)

    with HubServer((host, port), HubHandler) as httpd:
        port = httpd.server_address[1]  # the real port when started with --port 0
        plans = load_plans()
        audits = load_audits()
        bound = httpd.server_address[0]
        ips = local_ips() if bound == "0.0.0.0" else [bound]
        print(f"\nplan-review-hub running on {host}:{port}")
        print(f"  source: {CFG['source']}  plans: {_abs(CFG['plansDir'])}  state: {state_dir()}")
        if CFG.get("token"):
            print(f"  token:  set (required){f', kept in {token_kept}' if token_kept else ''}")
            print("          reviewers open a URL below once with the token as its 'token' query parameter")
        else:
            print("  token:  not set")
            print(access_note(bound))
        print()
        for ip in ips:
            print(f"  HUB    http://{ip}:{port}/")
            for p in plans:
                url = hub_url((p["id"],)) if p.get("_is_hub") else plan_url((), p["id"])
                print(f"    {p['num']}  http://{ip}:{port}{urllib.parse.quote(url)}")
            for a in audits:
                print(f"    audit  http://{ip}:{port}/audit/{urllib.parse.quote(a['id'])}")
        if not plans:
            print(f"  (no plans found — see examples/plans/ for sample plans)")
        print(flush=True)  # a parent reading a pipe or file needs the port now
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")


if __name__ == "__main__":
    main()
