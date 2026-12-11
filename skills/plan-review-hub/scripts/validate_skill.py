#!/usr/bin/env python3
"""Validate plan-review-hub skill packaging and runtime smoke checks."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CheckError(Exception):
    pass


def rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CheckError(f"Missing required file: {rel(path)}") from exc


def check_skill_frontmatter() -> None:
    path = ROOT / "SKILL.md"
    text = read_text(path)
    match = re.match(r"\A---\n(?P<body>.*?)\n---\n", text, re.DOTALL)
    if not match:
        raise CheckError("SKILL.md must start with YAML frontmatter delimited by ---")

    fields: dict[str, str] = {}
    current_key = None
    for raw in match.group("body").splitlines():
        if not raw.strip():
            continue
        if raw.startswith((" ", "\t")) and current_key:
            fields[current_key] += " " + raw.strip()
            continue
        key, sep, value = raw.partition(":")
        if not sep:
            raise CheckError(f"Invalid frontmatter line in SKILL.md: {raw}")
        current_key = key.strip()
        fields[current_key] = value.strip()

    if fields.get("name") != "plan-review-hub":
        raise CheckError("SKILL.md frontmatter name must be plan-review-hub")
    description = fields.get("description", "")
    if not description:
        raise CheckError("SKILL.md frontmatter description is required")
    for term in ("Codex", "Claude Code", "coding-agent"):
        if term not in description:
            raise CheckError(f"SKILL.md description should mention {term!r}")


def check_openai_yaml() -> None:
    path = ROOT / "agents" / "openai.yaml"
    text = read_text(path)
    required = [
        "interface:",
        'display_name: "Plan Review Hub"',
        'short_description: "Review and dispatch implementation plans"',
        "default_prompt:",
        "$plan-review-hub",
    ]
    for needle in required:
        if needle not in text:
            raise CheckError(f"{rel(path)} is missing expected content: {needle}")


def load_json(path: Path) -> object:
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise CheckError(f"Invalid JSON in {rel(path)}: {exc}") from exc


def check_plan_json(path: Path) -> None:
    data = load_json(path)
    if not isinstance(data, dict):
        raise CheckError(f"{rel(path)} must contain a JSON object")
    plan_id = data.get("id")
    if not isinstance(plan_id, str) or not plan_id:
        raise CheckError(f"{rel(path)} must define a non-empty string id")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", plan_id):
        raise CheckError(f"{rel(path)} id must be URL-safe lowercase kebab-case")
    if not data.get("title"):
        raise CheckError(f"{rel(path)} must define title")
    docs = data.get("docs", [])
    if not isinstance(docs, list):
        raise CheckError(f"{rel(path)} docs must be a list")
    for doc in docs:
        if not isinstance(doc, str):
            raise CheckError(f"{rel(path)} docs entries must be strings")
        doc_path = path.parent / doc
        if not doc_path.is_file():
            raise CheckError(f"{rel(path)} references missing doc: {doc}")
    decisions = data.get("decisions", [])
    if not isinstance(decisions, list):
        raise CheckError(f"{rel(path)} decisions must be a list")
    for decision in decisions:
        if not isinstance(decision, dict) or not decision.get("id") or not decision.get("q"):
            raise CheckError(f"{rel(path)} has an invalid decision entry")
        options = decision.get("options", [])
        if not isinstance(options, list) or not options:
            raise CheckError(f"{rel(path)} decision {decision.get('id')} needs options")


def check_audit_json(path: Path) -> None:
    data = load_json(path)
    if not isinstance(data, dict):
        raise CheckError(f"{rel(path)} must contain a JSON object")
    audit_id = data.get("id")
    if audit_id is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(audit_id)):
        raise CheckError(f"{rel(path)} id must be URL-safe lowercase kebab-case")
    findings = data.get("findings", [])
    if not isinstance(findings, list):
        raise CheckError(f"{rel(path)} findings must be a list")
    for finding in findings:
        if not isinstance(finding, dict):
            raise CheckError(f"{rel(path)} has a non-object finding entry")
        status = finding.get("status", "bug")
        if status not in ("bug", "fixed", "fine"):
            raise CheckError(f"{rel(path)} finding status must be bug|fixed|fine, got {status!r}")
        for key in ("before", "after"):
            if key in finding and not isinstance(finding[key], list):
                raise CheckError(f"{rel(path)} finding {key} must be a list")


def check_json_files() -> None:
    load_json(ROOT / "plan-review-hub.config.json")
    for pattern in ("examples/plans/*/plan.json", "plans/*/plan.json"):
        for path in sorted(ROOT.glob(pattern)):
            check_plan_json(path)
    for pattern in ("examples/audits/*.json", ".planning-hub/audits/*.json"):
        for path in sorted(ROOT.glob(pattern)):
            check_audit_json(path)
    progress_path = ROOT / ".planning-hub" / "progress.json"
    if progress_path.exists():
        load_json(progress_path)


def child_env() -> dict:
    """Environment for child processes: the live hub's settings (token, port,
    title...) must not leak in, and output must decode as UTF-8."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAN_HUB_")}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_checked(cmd: list[str]) -> None:
    result = subprocess.run(cmd, cwd=ROOT, env=child_env(), encoding="utf-8",
                            errors="replace", capture_output=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise CheckError(f"Command failed: {' '.join(cmd)}\n{detail}")


def check_hub_assets() -> None:
    for name in ("hub.css", "hub.js", "sync.js", "themes/default.css"):
        read_text(ROOT / "assets" / name)


def check_server_syntax() -> None:
    files = sorted(rel(p) for d in ("scripts", "scripts/prh") for p in (ROOT / d).glob("*.py"))
    if "scripts/prh/handler.py" not in files:
        raise CheckError("Missing required package: scripts/prh/")
    run_checked([sys.executable, "-m", "py_compile", *files])


def run_test_suite() -> None:
    run_checked([sys.executable, "scripts/run_tests.py"])  # every test_*.py


def run_bench() -> None:
    sys.stdout.flush()  # the budgets print as they are measured
    if subprocess.run([sys.executable, "scripts/bench_hub.py"], cwd=ROOT, env=child_env()).returncode:
        raise CheckError("a speed budget was missed (see above)")


def fetch_json(url: str) -> object:
    with urllib.request.urlopen(url, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=3) as response:
        return response.read().decode("utf-8")


def smoke_server() -> None:
    work = Path(tempfile.mkdtemp(prefix="prh-smoke-"))
    log_path = work / "server.log"
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "serve.py"),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--plans",
        str(ROOT / "examples" / "plans"),
        "--audits",
        str(ROOT / "examples" / "audits"),
        "--state",
        str(work / "state"),
    ]
    env = child_env()
    proc = None
    try:
        with log_path.open("wb") as log:
            proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.time() + 5
        while True:
            output = log_path.read_text(encoding="utf-8", errors="replace")
            listening = re.search(r"running on 127\.0\.0\.1:(\d+)\n", output)
            if listening:
                break
            if proc.poll() is not None or time.time() > deadline:
                raise CheckError(f"Smoke server did not start:\n{output.strip()}")
            time.sleep(0.02)

        port = int(listening.group(1))
        base = f"http://127.0.0.1:{port}"
        if fetch_json(f"{base}/healthz").get("status") != "ok":
            raise CheckError("Smoke server did not become healthy")
        index = fetch_text(f"{base}/")
        plan = fetch_text(f"{base}/plan/api-versioning")
        audit = fetch_text(f"{base}/audit/operator-precedence-sweep")
        for probe in ("/assets/....//SKILL.md", "/assets/themes/....//....//SKILL.md",
                      "/assets/..././scripts/serve.py"):
            try:
                fetch_text(base + probe)
            except urllib.error.HTTPError as exc:
                with exc:
                    if exc.code == 404:
                        continue
            raise CheckError(f"Smoke {probe} did not return 404 (path traversal)")
        with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
            sock.sendall(b"GET /assets/x\x00y HTTP/1.1\r\nHost: x\r\n\r\n")
            if not re.match(rb"HTTP/1\.[01] 404 ", sock.makefile("rb").readline()):
                raise CheckError("Smoke /assets/ path with a NUL did not return 404")
        if "Plan Review Hub" not in index:
            raise CheckError("Smoke index did not render Plan Review Hub")
        if "API versioning strategy" not in plan:
            raise CheckError("Smoke plan page did not render expected example plan")
        if "Findings audit" not in audit or "Needs fixing" not in audit:
            raise CheckError("Smoke audit page did not render the example findings audit")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        shutil.rmtree(work, ignore_errors=True)


def check_provider_wording() -> None:
    """Keep provider names out of core workflow text except labelled provider sections."""
    skill = read_text(ROOT / "SKILL.md")
    provider_section = "For provider-specific install and dispatch notes"
    if provider_section not in skill:
        raise CheckError("SKILL.md should point provider-specific details to references/provider-notes.md")
    notes = read_text(ROOT / "references" / "provider-notes.md")
    for heading in ("## Codex", "## Claude Code"):
        if heading not in notes:
            raise CheckError(f"references/provider-notes.md is missing {heading}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="start the server, fetch smoke-test pages and run the test suite")
    parser.add_argument("--no-tests", action="store_true", help="with --smoke, leave the test suite out (CI runs it itself)")
    parser.add_argument("--bench", action="store_true", help="check the speed budgets (scripts/bench_hub.py)")
    args = parser.parse_args()

    checks = [
        ("skill frontmatter", check_skill_frontmatter),
        ("Codex UI metadata", check_openai_yaml),
        ("JSON and plan docs", check_json_files),
        ("hub assets", check_hub_assets),
        ("server syntax", check_server_syntax),
        ("provider wording", check_provider_wording),
    ]
    if args.smoke:
        checks.append(("Python server smoke", smoke_server))
        if not args.no_tests:
            checks.append(("test suite", run_test_suite))
    if args.bench:
        checks.append(("speed budgets", run_bench))

    failed = False
    for label, fn in checks:
        try:
            fn()
            print(f"ok: {label}")
        except CheckError as exc:
            failed = True
            print(f"fail: {label}: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
