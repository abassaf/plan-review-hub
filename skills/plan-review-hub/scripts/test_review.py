#!/usr/bin/env python3
"""Tests for review mode: review_branch.py, and the hub page of a plan it writes.

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_review.py
"""

import concurrent.futures
import contextlib
import hashlib
import io
import json
import ntpath
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import loader, markdown, pages  # noqa: E402
import review_branch  # noqa: E402


# Runs build_review and exits with status 9, as a kill would, right after
# file-system step number argv[2]: a folder made (os.mkdir, also inside
# os.makedirs), a file written (write_new), or plan.json's publish (os.link,
# then os.unlink of the temp file).
KILL_CHILD = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import review_branch
kill_at, done = int(sys.argv[2]), [0]

def counted(real):
    def call(*a, **kw):
        out = real(*a, **kw)
        done[0] += 1
        if done[0] == kill_at:
            os._exit(9)
        return out
    return call

os.mkdir = counted(os.mkdir)
os.link = counted(os.link)
os.unlink = counted(os.unlink)
os.replace = counted(os.replace)
os.rmdir = counted(os.rmdir)
review_branch.write_new = counted(review_branch.write_new)
if hasattr(review_branch, 'ReviewDirectory'):
    review_branch.ReviewDirectory.write = counted(review_branch.ReviewDirectory.write)
review_branch.build_review(*json.loads(sys.argv[3]))
"""


def run_git(repo, *args, input=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    # no detached `git maintenance run --auto` (git 2.56 starts one after a commit):
    # it takes objects/maintenance.lock while a test snapshots .git
    return subprocess.run(["git", "-C", repo, "-c", "maintenance.auto=false", *args], input=input,
                          capture_output=True, check=True, env=env).stdout.decode()


RENAMED = "".join("Line %d of a long document that keeps its content when renamed.\n" % i for i in range(30))
REFUSED = "existing folder has no plan.json"


SAVED_PATH = []


def setUpModule():
    # On macOS /usr/bin/git only looks up the developer tools' git and runs it,
    # which doubles the cost of each of the many git calls made here. Skipping it
    # means this file cannot catch a regression specific to the /usr/bin/git shim.
    if sys.platform == "darwin" and shutil.which("git") == "/usr/bin/git":
        real = subprocess.run(["xcrun", "--find", "git"], capture_output=True, text=True,
                              check=True).stdout.strip()
        SAVED_PATH.append(os.environ["PATH"])
        os.environ["PATH"] = os.path.dirname(real) + os.pathsep + SAVED_PATH[-1]


def tearDownModule():  # not a module cleanup: 3.9 skips those without this function
    if SAVED_PATH:
        os.environ["PATH"] = SAVED_PATH.pop()


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """The repository every test starts from, built once; each test gets a copy."""
        cls.template = tempfile.mkdtemp(prefix="prh-review-template-")
        cls.addClassCleanup(shutil.rmtree, cls.template, ignore_errors=True)
        cls.build_repo(cls.template)

    @classmethod
    def build_repo(cls, repo):
        def write(rel, data):
            cls.write_file(repo, rel, data)

        def commit(msg):
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-q", "-m", msg)

        run_git(repo, "init", "-q", "-b", "main")
        write("keep.md", "# Keep\n")
        write("edit.md", "# Edit\n\n- one\n- two\n")
        write("gone.md", "bye\n")
        write("docs/old-name.md", RENAMED)
        write("img.bin", b"\x89PNG\x00\x01\x02")
        commit("base")
        run_git(repo, "checkout", "-q", "-b", "t3/feature")
        write("edit.md", "# Edit\n\n- one\n- two, edited\n")
        os.remove(os.path.join(repo, "gone.md"))
        os.makedirs(os.path.join(repo, "notes"))
        os.rename(os.path.join(repo, "docs/old-name.md"), os.path.join(repo, "notes/new-name.md"))
        write("added.md", "new file\n")
        write("img.bin", b"\x89PNG\x00\x09")
        commit("feature work")
        run_git(repo, "checkout", "-q", "main")
        write("keep.md", "# Keep\n\nmain moved on\n")
        commit("main moves")

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="prh-review-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        self.plans = os.path.join(self.tmp, "plans")
        shutil.copytree(self.template, self.repo, symlinks=True)
        run_git(self.repo, "update-index", "-q", "--refresh")  # the copied files are new to the index

    def write(self, rel, data):
        self.write_file(self.repo, rel, data)

    @staticmethod
    def write_file(repo, rel, data):
        path = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(path, mode) as f:
            f.write(data)

    def commit(self, msg):
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", msg)

    def repo_state(self):
        files = sorted(os.path.relpath(os.path.join(d, f), self.repo)
                       for d, dirs, fs in os.walk(self.repo) if ".git" not in d.split(os.sep) for f in fs)
        return (run_git(self.repo, "rev-parse", "HEAD"), run_git(self.repo, "for-each-ref"),
                run_git(self.repo, "status", "--porcelain", "--ignored"),
                run_git(self.repo, "stash", "list"), files)

    def build(self, **kw):
        args = dict(repo=self.repo, base="main", head="t3/feature", pr="https://github.com/o/r/pull/17",
                    plans=self.plans)
        args.update(kw)
        return review_branch.build_review(args.pop("repo"), args.pop("base"), args.pop("head"),
                                          args.pop("pr"), args.pop("plans"), **args)

    def load(self, plan_dir):
        with open(os.path.join(plan_dir, "plan.json")) as f:
            return json.load(f)

    def read(self, plan_dir, rel, mode="r"):
        with open(os.path.join(plan_dir, rel), mode) as f:
            return f.read()

    def snap(self, plan_dir, path, side="after"):
        """The snapshot plan.json points at for path's side."""
        entry = [e for e in self.load(plan_dir)["docs"] if isinstance(e, dict) and e["path"] == path][0]
        return self.read(plan_dir, entry[side])

    def test_refresh_keeps_authored_docs_and_old_snapshots(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        plan["review"]["ticket"] = {"owner": "T"}
        plan["title"] = "Authored title"
        hand = ["./after/edit.md", {"path": "manual", "after": "after/./edit.md"}]
        hand.append(dict(next(doc for doc in plan["docs"] if isinstance(doc, dict) and doc["path"] == "edit.md"),
                         path="author-comparison", context="keep this comparison"))
        plan["docs"].extend(hand)
        self.write_file(plan_dir, "plan.json", json.dumps(plan))
        self.write_file(plan_dir, "summary.md", "# Authored summary\n")
        self.write_file(plan_dir, ".review-staging/keep.md", "keep")
        self.write_file(plan_dir, ".review-pending.json", "pending")
        os.link(os.path.join(plan_dir, "after/edit.md"), os.path.join(plan_dir, "note.md"))
        old = self.files(plan_dir)
        self.plumbing_commit("t3/feature", [(b"100644", "blob", b"refreshed\n", b"edit.md")])

        messages = io.StringIO()
        with contextlib.redirect_stderr(messages):
            self.assertEqual(self.build(pr=None), plan_dir)
        self.assertEqual(len(messages.getvalue().splitlines()), 3)
        for decision in ("replaced 5 legacy generated file entries", "kept the legacy summary.md",
                         "kept author-modified doc author-comparison"):
            self.assertIn(decision, messages.getvalue())
        new = self.load(plan_dir)
        record = new["review"]["generation"]
        self.assertIsNone(record["previous"])
        self.assertEqual(new["docs"][:5], [record["summary"], "summary.md", *hand])
        self.assertEqual((new["title"], new["review"]["ticket"], new["review"]["pr"]),
                         (plan["title"], plan["review"]["ticket"], plan["review"]["pr"]))
        self.assertEqual(self.snap(plan_dir, "edit.md"), "refreshed\n")
        observed = self.files(plan_dir)
        self.assertEqual({name: observed[name] for name in old if name != "plan.json"},
                         {name: data for name, data in old.items() if name != "plan.json"})
        self.assertTrue(os.path.samefile(os.path.join(plan_dir, "after/edit.md"), os.path.join(plan_dir, "note.md")))

        new["docs"] = [doc for doc in new["docs"] if not isinstance(doc, dict) or doc["path"] != "edit.md"]
        self.write_file(plan_dir, "plan.json", json.dumps(new))
        self.build()
        next_plan = self.load(plan_dir)
        self.assertEqual(next_plan["review"]["generation"]["previous"], record["id"])
        self.assertEqual(self.snap(plan_dir, "edit.md"), "refreshed\n")
        self.assertEqual(self.read(plan_dir, record["summary"]), observed[record["summary"]].decode())

    def test_replace_failure_releases_the_lock_and_preserves_the_published_plan(self):
        plan_dir = self.build()
        before = self.read(plan_dir, "plan.json", "rb")
        with mock.patch.object(review_branch.os, "replace", side_effect=OSError("injected replacement error")), \
                self.assertRaisesRegex(review_branch.ReviewError, "injected replacement error"):
            self.build()
        self.assertEqual(self.read(plan_dir, "plan.json", "rb"), before)
        self.assertFalse(os.path.lexists(os.path.join(plan_dir, ".prh-refresh-lock")))
        self.assertEqual(self.build(), plan_dir)
        self.assertNotEqual(self.read(plan_dir, "plan.json", "rb"), before)

    def test_shared_ref_refreshes_from_a_linked_checkout(self):
        plan_dir = self.build()
        worktree = os.path.join(self.tmp, "worktree")
        run_git(self.repo, "worktree", "add", "--detach", worktree, "main")
        original = self.load(plan_dir)["review"]
        self.assertEqual(self.build(repo=worktree), plan_dir)
        current = self.load(plan_dir)["review"]
        self.assertEqual(current["commonDir"], original["commonDir"])
        self.assertEqual(current["repo"], worktree)
        self.build(head="HEAD", plan_id="local-head")
        with self.assertRaisesRegex(review_branch.ReviewError, "original checkout"):
            self.build(repo=worktree, head="HEAD", plan_id="local-head", from_repo=self.repo)
        for head in ("refs/worktree/private", "refs/bisect/private", "refs/rewritten/private"):
            run_git(self.repo, "update-ref", head, "main")
            self.build(head=head, plan_id=review_branch.slug(head))
            with self.assertRaisesRegex(review_branch.ReviewError, "original checkout"):
                self.build(repo=worktree, head=head, from_repo=self.repo)
        run_git(worktree, "update-ref", "refs/worktree/private", "main")
        self.build(head="worktree/private", plan_id="short-local-head")
        with self.assertRaisesRegex(review_branch.ReviewError, "original checkout"):
            self.build(repo=worktree, head="worktree/private", plan_id="short-local-head", from_repo=self.repo)

    def test_legacy_checkout_adoption_needs_the_exact_path(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        plan["review"].pop("commonDir", None)
        self.write_file(plan_dir, "plan.json", json.dumps(plan))
        moved = self.repo + " moved"
        os.rename(self.repo, moved)
        with self.assertRaisesRegex(review_branch.ReviewError, "--from-repo"):
            self.build(repo=moved, from_repo=self.repo + " ")
        self.assertEqual(self.build(repo=moved, from_repo=self.repo), plan_dir)
        self.assertEqual(self.load(plan_dir)["review"]["repo"], moved)

    def test_a_separate_checkout_cannot_adopt_a_shared_ref_implicitly(self):
        plan_dir = self.build()
        other = os.path.join(self.tmp, "separate-clone")
        shutil.copytree(self.repo, other)
        before = self.read(plan_dir, "plan.json", "rb")
        with self.assertRaisesRegex(review_branch.ReviewError, "repository differs"):
            self.build(repo=other)
        self.assertEqual(self.read(plan_dir, "plan.json", "rb"), before)

    def test_legacy_row_with_only_an_extra_field_stays_authored(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        row = next(d for d in plan["docs"] if isinstance(d, dict) and d["path"] == "edit.md")
        row["context"] = "Keep this authored field"
        self.write_file(plan_dir, "plan.json", json.dumps(plan))
        run_git(self.repo, "update-ref", "refs/heads/t3/feature", "main")
        self.build()
        self.assertIn(row, self.load(plan_dir)["docs"])

    def test_refresh_exclusively_creates_snapshot_files(self):
        plan_dir = self.build()
        before = self.read(plan_dir, "plan.json", "rb")
        real_open = os.open

        def collision(path, flags, mode=0o777, *, dir_fd=None):
            if os.path.basename(path) == "added.md" and flags & os.O_CREAT:
                fd = real_open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode, dir_fd=dir_fd)
                with os.fdopen(fd, "wb") as file:
                    file.write(b"An authored file at the new path\n")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.object(os, "open", collision), \
                self.assertRaisesRegex(review_branch.ReviewError, "File exists"):
            self.build()
        stage, = [name for name in os.listdir(plan_dir) if name.startswith("snapshots-")]
        self.assertEqual(self.read(plan_dir, stage + "/after/added.md"), "An authored file at the new path\n")
        self.assertEqual(self.read(plan_dir, "plan.json", "rb"), before)

    def test_refresh_reports_the_original_error_if_lock_release_fails(self):
        plan_dir = self.build()
        before = self.read(plan_dir, "plan.json", "rb")
        with mock.patch.object(os, "replace", side_effect=OSError("initial publication error")), \
                mock.patch.object(os, "rmdir", side_effect=OSError("injected cleanup error")), \
                self.assertRaisesRegex(review_branch.ReviewError, "injected cleanup error.*initial publication error"):
            self.build()
        self.assertEqual(self.read(plan_dir, "plan.json", "rb"), before)

    def test_refresh_updates_only_the_previous_default_tagline(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        plan["review"].pop("defaultTagline", None)  # a shipped legacy folder
        self.write_file(plan_dir, "plan.json", json.dumps(plan))
        run_git(self.repo, "update-ref", "refs/heads/t3/feature", "main")
        self.build()
        current = self.load(plan_dir)
        self.assertTrue(current["tagline"].startswith("0 files changed, +0 −0,"))
        self.assertEqual(current["tagline"], current["review"]["defaultTagline"])
        current["tagline"] += " "  # even a one-byte author edit is kept
        self.write_file(plan_dir, "plan.json", json.dumps(current))
        self.plumbing_commit("t3/feature", [(b"100644", "blob", b"new\n", b"new.md")])
        self.build()
        latest = self.load(plan_dir)
        self.assertEqual(latest["tagline"], current["tagline"])
        self.assertTrue(latest["review"]["defaultTagline"].startswith("1 file changed, +1 −0,"))

    def test_refuses_false_manifest_claims_and_keeps_author_edits(self):
        plan_dir = self.build()
        self.build()
        plan = self.load(plan_dir)
        record = plan["review"]["generation"]
        prefix = "snapshots-" + record["id"] + "/"
        manifest_path = prefix + "manifest.json"
        actual = self.read(plan_dir, manifest_path, "rb")
        manifest = json.loads(actual)
        self.write_file(plan_dir, prefix + "after/manual/notes.md", "authored")
        self.write_file(plan_dir, prefix + "after/edit.md", "replacement")
        plan["docs"].append("./" + prefix + "after/edit.md")
        plan["docs"].append({"path": "manual", "after": prefix + "after/manual/notes.md"})
        for path in ("after/manual", "after/manual/notes.md", "../plan.json"):
            claimed = dict(manifest, files=dict(manifest["files"], **{path: 0}))
            forged = json.dumps(claimed).encode()
            self.write_file(plan_dir, manifest_path, forged)
            self.write_file(plan_dir, "plan.json", json.dumps(plan))
            with self.assertRaisesRegex(review_branch.ReviewError, "manifest does not match"):
                self.build()
            record["manifestSha256"] = hashlib.sha256(forged).hexdigest()
            self.write_file(plan_dir, "plan.json", json.dumps(plan))
            with self.assertRaisesRegex(review_branch.ReviewError, "invalid published manifest inventory"):
                self.build()
            record["manifestSha256"] = hashlib.sha256(actual).hexdigest()
        self.write_file(plan_dir, manifest_path, actual)
        self.write_file(plan_dir, "plan.json", json.dumps(plan))
        self.build()
        self.assertEqual(self.read(plan_dir, prefix + "after/edit.md"), "replacement")
        self.assertEqual(self.read(plan_dir, prefix + "after/manual/notes.md"), "authored")
        self.assertEqual(self.load(plan_dir)["docs"][1:3], plan["docs"][-2:])

    def test_refresh_cannot_follow_a_generation_link_or_remove_a_lock_link(self):
        plan_dir = self.build()
        self.build()
        plan = self.load(plan_dir)
        target = os.path.join(plan_dir, "snapshots-" + plan["review"]["generation"]["id"])
        outside = os.path.join(self.tmp, "outside")
        os.rename(target, outside)
        os.symlink(outside, target, target_is_directory=True)
        saved = self.files(outside)
        with self.assertRaisesRegex(review_branch.ReviewError, "expected an ordinary directory"):
            self.build()
        lock = os.path.join(plan_dir, ".prh-refresh-lock")
        os.symlink(outside, lock, target_is_directory=True)
        with self.assertRaisesRegex(review_branch.ReviewError, "refresh lock is occupied"):
            self.build()
        self.assertTrue(os.path.islink(lock))
        self.assertEqual(self.files(outside), saved)

    def test_refresh_refuses_a_hardlinked_plan_or_manifest(self):
        plan_dir = self.build()
        meta = os.path.join(plan_dir, "plan.json")
        alias = meta + ".tmp"
        os.link(meta, alias)
        with self.assertRaisesRegex(review_branch.ReviewError, r"plan\.json\.tmp.*no run is active"):
            self.build()
        self.assertTrue(os.path.samefile(meta, alias))
        os.unlink(alias)
        self.build()
        gid = self.load(plan_dir)["review"]["generation"]["id"]
        manifest = os.path.join(plan_dir, "snapshots-" + gid, "manifest.json")
        os.link(manifest, alias)
        with self.assertRaisesRegex(review_branch.ReviewError, "manifest.json.*multiple hard links"):
            self.build()
        self.assertTrue(os.path.samefile(manifest, alias))

    def test_refresh_refuses_an_edit_or_other_refresh_during_staging(self):
        plan_dir = self.build()
        original = self.load(plan_dir)
        original["review"]["ticket"] = "saved by an editor"
        real = review_branch.ReviewDirectory.write

        def editor(folder, name, content, mode=None):
            if name == "plan.json.tmp":
                with self.assertRaisesRegex(review_branch.ReviewError, "refresh lock is occupied"):
                    self.build()
                self.write_file(plan_dir, "plan.json", json.dumps(original))
            return real(folder, name, content, mode)

        with mock.patch.object(review_branch.ReviewDirectory, "write", editor), \
                self.assertRaisesRegex(review_branch.ReviewError, "plan.json changed during refresh"):
            self.build()
        self.assertEqual(self.load(plan_dir), original)
        self.assertFalse(os.path.lexists(os.path.join(plan_dir, ".prh-refresh-lock")))
        self.assertEqual(self.build(), plan_dir)
        self.assertEqual(self.load(plan_dir)["review"]["ticket"], "saved by an editor")

    def test_refresh_interruption_keeps_the_old_view_and_never_reuses_the_stage(self):
        plan_dir = self.build()
        before = self.load(plan_dir)
        published = []
        for step in range(1, 40):
            plans = os.path.join(self.tmp, f"refresh-{step}")
            shutil.copytree(self.plans, plans)
            plan_dir = os.path.join(plans, "t3-feature")
            old_names = set(os.listdir(plan_dir))
            args = json.dumps([self.repo, "main", "t3/feature", None, plans])
            proc = subprocess.run([sys.executable, "-c", KILL_CHILD, HERE, str(step), args], capture_output=True)
            if proc.returncode == 0:
                break
            self.assertEqual(proc.returncode, 9, proc.stderr.decode())
            lock = os.path.join(plan_dir, ".prh-refresh-lock")
            generations = set(os.listdir(plan_dir)) - old_names - {".prh-refresh-lock"}
            if "generation" in self.load(plan_dir)["review"]:
                published.append(step)
            else:
                self.assertEqual(self.load(plan_dir), before)
            self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
            for stage in generations:
                self.write_file(plan_dir, stage + "/hand.md", "stage content")
            if os.path.isdir(lock):
                with self.assertRaisesRegex(review_branch.ReviewError, "lock is occupied"):
                    self.build(plans=plans)
                os.rmdir(lock)
            self.build(plans=plans)
            for stage in generations:
                self.assertEqual(self.read(plan_dir, stage + "/hand.md"), "stage content")
        self.assertGreater(step, 12)
        self.assertEqual(published, [step - 2, step - 1])

    def test_refresh_recomputes_renames_readds_and_base_without_touching_siblings(self):
        run_git(self.repo, "branch", "sibling", "t3/feature")
        sibling = self.build(head="sibling")
        saved_sibling = self.tree(sibling)
        plan_dir = self.build()
        run_git(self.repo, "checkout", "-q", "t3/feature")
        self.write("turn/child.md", "child\n")
        self.write("flip", "file\n")
        self.commit("add opposite shapes")
        self.build()
        old = self.load(plan_dir)
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
        self.assertTrue(any(isinstance(doc, dict) and doc.get("status") == "D" for doc in old["docs"]))
        run_git(self.repo, "mv", "notes/new-name.md", "notes/temporary.md")
        run_git(self.repo, "mv", "notes/temporary.md", "notes/New-Name.md")
        os.unlink(os.path.join(self.repo, "flip"))
        shutil.rmtree(os.path.join(self.repo, "turn"))
        self.write("flip/child.md", "new child\n")
        self.write("turn", "new file\n")
        self.write("gone.md", "Restored text\n")
        self.commit("rename, swap and re-add")
        self.build()
        self.assertEqual(self.snap(plan_dir, "gone.md"), "Restored text\n")
        self.assertEqual(self.snap(plan_dir, "notes/New-Name.md"), RENAMED)
        self.assertEqual(self.snap(plan_dir, "turn"), "new file\n")
        self.assertEqual(self.snap(plan_dir, "flip/child.md"), "new child\n")
        self.build(base="t3/feature~1")
        current = self.load(plan_dir)
        self.assertNotEqual(old["review"]["mergeBase"], current["review"]["mergeBase"])
        self.assertEqual(current["review"]["baseSha"], current["review"]["mergeBase"])
        self.assertEqual(self.tree(sibling), saved_sibling)

    def test_refresh_reader_can_finish_with_the_old_loaded_plan(self):
        plan_dir = self.build()
        self.build()
        with mock.patch.dict(loader.CFG, {"plansDir": self.plans}):
            old = loader.find_plan("t3-feature")
            self.plumbing_commit("t3/feature", [(b"100644", "blob", b"New body\n", b"edit.md")])
            self.build()
            current = loader.find_plan("t3-feature")
            self.assertNotEqual(loader.plan_version(old), loader.plan_version(current))
            old_html = pages.render_plan(old, [old], "")
            new_html = pages.render_plan(current, [current], "")
            self.assertIn("edited", old_html)
            self.assertNotIn("New body", old_html)
            self.assertIn("New body", new_html)
            self.assertEqual(loader.plan_version(current), loader.plan_version(loader.plan_for_version("t3-feature")))

    def test_version_uses_loaded_generation_even_without_snapshot_stats(self):
        plan_dir = self.build(head="main")
        self.build(head="main")
        with mock.patch.dict(loader.CFG, {"plansDir": self.plans}):
            old = loader.plan_for_version("main")
            self.build(head="main")
            new = loader.plan_for_version("main")
            self.assertEqual(new["_dir"], plan_dir)
            self.assertEqual(old["review"]["headSha"], new["review"]["headSha"])
            # The stat of plan.json is already new in both versions. With the
            # summaries gone, only the revision loaded by each request differs.
            old["docs"] = new["docs"] = []
            self.assertNotEqual(loader.plan_version(old), loader.plan_version(new))

    def test_windows_reparse_directory_is_not_plain(self):
        junction = types.SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
        self.assertFalse(review_branch.plain(junction, stat.S_ISDIR))

    def tree(self, root):
        """root and everything under it, links not followed: mode, mtime in
        ns, and the bytes of each file (the target of each link)."""
        out = {}
        paths = [root] + [os.path.join(d, n) for d, dirs, fs in os.walk(root) for n in dirs + fs]
        for path in paths:
            st = os.lstat(path)
            data = None
            if stat.S_ISREG(st.st_mode):
                with open(path, "rb") as f:
                    data = f.read()
            elif stat.S_ISLNK(st.st_mode):
                data = os.readlink(path)
            out[os.path.relpath(path, root)] = (st.st_mode, st.st_mtime_ns, data)
        return out

    def files(self, root):
        """Every file under root, by "/"-separated path, with its bytes."""
        return {k.replace(os.sep, "/"): v[2] for k, v in self.tree(root).items() if stat.S_ISREG(v[0])}

    def plumbing_commit(self, ref, entries, parent="main", msg="plumbing"):
        """Commit parent's tree with top-level entries [(mode, type, data or sha,
        name bytes)] added or replaced (mode None removes name), built with git plumbing so names the file
        system would reject still work."""
        listing = subprocess.run(["git", "-C", self.repo, "ls-tree", "-z", parent],
                                 capture_output=True, check=True).stdout
        rows = {r.split(b"\t", 1)[1]: r for r in listing.split(b"\0") if r}
        for mode, kind, data, name in entries:
            if mode is None:
                del rows[name]
                continue
            sha = data if kind != "blob" else run_git(self.repo, "hash-object", "-w", "--stdin", input=data).strip()
            rows[name] = b"%s %s %s\t%s" % (mode, kind.encode(), sha.encode(), name)
        tree = run_git(self.repo, "mktree", "-z", input=b"".join(r + b"\0" for r in rows.values())).strip()
        sha = run_git(self.repo, "commit-tree", tree, "-p", parent, "-m", msg).strip()
        run_git(self.repo, "update-ref", "refs/heads/" + ref, sha)
        return sha

    def test_statuses_snapshots_and_contract(self):
        state = self.repo_state()
        plan_dir = self.build()
        self.assertEqual(state, self.repo_state(), "the repository must be left untouched")
        self.assertEqual(os.path.basename(plan_dir), "t3-feature")
        plan = self.load(plan_dir)
        self.assertEqual(list(plan), ["id", "kind", "title", "tagline", "branch", "review", "generatedAt",
                                      "docs", "decisions"])
        self.assertEqual(plan["kind"], "review")
        self.assertEqual(plan["id"], "t3-feature")
        self.assertEqual(plan["decisions"], [])
        self.assertEqual(plan["title"], "Review: t3/feature")
        self.assertEqual(plan["tagline"], "5 files changed, +2 −2, t3/feature against main.")
        rv = plan["review"]
        self.assertEqual(rv["headSha"], run_git(self.repo, "rev-parse", "t3/feature").strip())
        self.assertEqual(rv["baseSha"], run_git(self.repo, "rev-parse", "main").strip())
        self.assertEqual(rv["mergeBase"], run_git(self.repo, "merge-base", "main", "t3/feature").strip())
        self.assertEqual((rv["base"], rv["head"], rv["pr"]), ("main", "t3/feature", "https://github.com/o/r/pull/17"))
        self.assertEqual(rv["repo"], os.path.realpath(self.repo))
        self.assertEqual(sorted(rv), ["base", "baseSha", "commonDir", "defaultTagline", "head", "headSha", "mergeBase", "pr", "repo"])
        self.assertEqual(plan["docs"][0], "summary.md")
        entries = {e["path"]: e for e in plan["docs"][1:]}
        self.assertEqual(entries["added.md"], {"path": "added.md", "status": "A", "before": None,
                                               "after": "after/added.md", "added": 1, "removed": 0,
                                               "oldMode": None, "newMode": "100644", "generated": True})
        self.assertEqual(entries["edit.md"]["status"], "M")
        self.assertEqual(entries["gone.md"], {"path": "gone.md", "status": "D", "before": "before/gone.md",
                                              "after": None, "added": 0, "removed": 1,
                                              "oldMode": "100644", "newMode": None, "generated": True})
        ren = entries["notes/new-name.md"]
        self.assertEqual((ren["status"], ren["old"], ren["before"], ren["after"]),
                         ("R", "docs/old-name.md", "before/docs/old-name.md", "after/notes/new-name.md"))
        self.assertEqual(entries["img.bin"], {"path": "img.bin", "status": "binary", "change": "M",
                                              "before": None, "after": None, "oldMode": "100644",
                                              "newMode": "100644", "generated": True})
        self.assertNotIn("keep.md", entries, "changes on main after the merge-base are not part of the review")
        # snapshots are exact
        self.assertEqual(self.snap(plan_dir, "edit.md", "before"), "# Edit\n\n- one\n- two\n")
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
        self.assertEqual(self.snap(plan_dir, "notes/new-name.md"), RENAMED)
        self.assertEqual(sorted(self.files(plan_dir)), sorted([
            "plan.json", "summary.md", "before/edit.md", "after/edit.md", "before/gone.md",
            "after/added.md", "before/docs/old-name.md", "after/notes/new-name.md"]),
            "no binary snapshots, no leftover temp files")
        summary = self.read(plan_dir, "summary.md")
        self.assertRegex(summary, r'(?m)^[0-9a-f]{12} "feature work"$')
        self.assertRegex(summary, r'(?m)^M binary +"img\.bin"$')
        self.assertRegex(summary, r'(?m)^R \+0 −0 +"docs/old-name\.md" → "notes/new-name\.md"$')
        self.assertRegex(summary, r'(?m)^head +"t3/feature" at [0-9a-f]{12}$')
        self.assertRegex(summary, r'(?m)^pull request "https://github\.com/o/r/pull/17"$')

    def test_refuses_path_escape(self):
        # A crafted tree with a ".." directory: git diff reports "../escape.md".
        blob = run_git(self.repo, "hash-object", "-w", "--stdin", input=b"pwned\n").strip()
        inner = run_git(self.repo, "mktree", input=("100644 blob %s\tescape.md\n" % blob).encode()).strip()
        base_tree = run_git(self.repo, "rev-parse", "main^{tree}").strip()
        listing = run_git(self.repo, "ls-tree", base_tree)
        tree = run_git(self.repo, "mktree", input=(listing + "040000 tree %s\t..\n" % inner).encode()).strip()
        evil = run_git(self.repo, "commit-tree", tree, "-p", "main", "-m", "evil").strip()
        run_git(self.repo, "update-ref", "refs/heads/evil", evil)
        state = self.repo_state()
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(head="evil")
        self.assertIn("escape", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape.md")))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "escape.md")))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "evil")))
        self.assertEqual(state, self.repo_state())

    def test_safe_target(self):
        root = os.path.join(self.tmp, "plan")
        for bad in ("", "/etc/passwd", "../x", "a/../../x", "a/./b", "a//b", "a\\..\\b", "a\0b", "a/"):
            with self.assertRaises(review_branch.ReviewError):
                review_branch.safe_target(root, bad)
        for good in ("a.md", "docs/a b.md", "..hidden", "a/..b/c", "ünï/çødé.md"):
            self.assertEqual(review_branch.safe_target(root, good), os.path.join(root, *good.split("/")))
        # legal with POSIX paths, refused only with the Windows rules below
        for good in ("CON", "con.txt", "COM¹", "a:b.md", "trail.", "trail ", "q?.md"):
            self.assertEqual(review_branch.safe_target("/plans/p", good, posixpath), "/plans/p/" + good)

    def test_windows_rules_via_ntpath(self):
        root = "C:\\plans\\t3-feature"
        for bad in ("a:b.md", "C:x.md", "notes.md:stream", "x\\y.md", "CON", "con.txt", "Com1.tar.gz",
                    "lpt9", "AUX .md", "nul", "dir/PRN/x.md", "trail.", "trail ", "dir./x.md", "dir /x.md",
                    "a<b.md", "q?.md", "pipe|.md", "tab\there.md", "../x", "a/../../x",
                    "COM¹", "com².txt", "LPT³", "lpt¹.md", "dir/Com³/x.md"):
            with self.assertRaises(review_branch.ReviewError, msg=bad):
                review_branch.safe_target(root, bad, ntpath)
        for good in ("console.md", "COM10.md", "com0", "lpt.md", "CONx", ".hidden", "a.b.c", "naïve.md",
                     "docs/a b.md", "x.CON", "COM⁴", "LPT²x"):
            self.assertEqual(review_branch.safe_target(root, good, ntpath),
                             ntpath.join(root, *good.split("/")), good)
        # containment alone: without the Windows rules, a drive-relative
        # segment would join onto another drive
        bare = types.SimpleNamespace(**{k: getattr(ntpath, k) for k in dir(ntpath) if not k.startswith("__")})
        self.assertEqual(bare.join(root, "before", "D:evil.md"), "D:evil.md")
        with self.assertRaises(review_branch.ReviewError):
            review_branch.safe_target(root, "D:evil.md", bare)
        self.assertEqual(review_branch.safe_target(root, "ok.md", bare), root + "\\ok.md")

    def test_names_windows_reserves_still_work_here(self):
        if os.name == "nt":
            self.skipTest("these names are refused on Windows")
        self.plumbing_commit("win", [(b"100644", "blob", b"device\n", b"con.txt"),
                                     (b"100644", "blob", b"dot\n", b"trail."),
                                     (b"100644", "blob", b"colon\n", b"a:b.md")])
        plan_dir = self.build(head="win")
        self.assertEqual([self.snap(plan_dir, n) for n in ("con.txt", "trail.", "a:b.md")],
                         ["device\n", "dot\n", "colon\n"])

    def test_existing_destination_is_refused_untouched(self):
        plan_dir = os.path.join(self.plans, "t3-feature")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)

        def empty():
            os.makedirs(plan_dir)

        def hand_written():
            for rel, data in (("plan.json", b'{"id": "t3-feature", "title": "Mine", "docs": []}'),
                              ("notes.md", b"mine\n"), ("before/edit.md", b"by hand\n"),
                              ("after/deep/x.md", b"x\n")):
                path = os.path.join(plan_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
            os.symlink(outside, os.path.join(plan_dir, "link"))

        def partial():  # what a killed first run leaves: no plan.json
            for rel in ("before/edit.md", "after/edit.md", "summary.md", "plan.json.tmp"):
                path = os.path.join(plan_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as f:
                    f.write("old run\n")

        def a_file():
            os.makedirs(self.plans)
            with open(plan_dir, "w") as f:
                f.write("a file\n")

        def dangling_link():
            os.makedirs(self.plans)
            os.symlink(os.path.join(self.tmp, "missing"), plan_dir)

        cases = ((empty, REFUSED), (hand_written, "must describe a review"), (partial, REFUSED),
                 (a_file, "expected an ordinary directory"), (dangling_link, "expected an ordinary directory"))
        for make, message in cases:
            shutil.rmtree(self.plans, ignore_errors=True)
            make()
            state = self.tree(self.plans)
            with self.assertRaisesRegex(review_branch.ReviewError, message):
                self.build()
            after = self.tree(self.plans)
            # Taking and releasing the lock changes the plan directory's own mtime.
            mode, mtime, content = after["t3-feature"]
            after["t3-feature"] = (mode, state["t3-feature"][1] if stat.S_ISDIR(mode) else mtime, content)
            self.assertEqual(after, state, make.__name__)
            before_race = self.tree(self.plans)
            with mock.patch.object(review_branch.os.path, "lexists", return_value=False), \
                    self.assertRaisesRegex(review_branch.ReviewError, "appeared during creation"):
                self.build()
            self.assertEqual(self.tree(self.plans), before_race, make.__name__)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--head", "t3/feature",
                                                 "--plans", self.plans]), 1)
        self.assertIn("expected an ordinary directory", err.getvalue())
        self.assertNotIn("delete", err.getvalue().lower())

    def test_killed_first_run_has_no_plan_json_until_the_last_step(self):
        ref_dir = self.build(plans=os.path.join(self.tmp, "plans-ref"))
        expected = self.files(ref_dir)
        expected_plan = json.loads(expected.pop("plan.json"))
        expected_plan.pop("generatedAt")
        finished = []

        def run_until(kill_at):  # each kill point in its own plans folder
            plans = os.path.join(self.tmp, "plans-%d" % kill_at)
            args = json.dumps([self.repo, "main", "t3/feature", "https://github.com/o/r/pull/17", plans])
            return kill_at, plans, subprocess.run(
                [sys.executable, "-c", KILL_CHILD, HERE, str(kill_at), args], capture_output=True)

        def runs(batch=min(8, os.cpu_count() or 1)):  # in step order, a batch running at a time
            with concurrent.futures.ThreadPoolExecutor(batch) as pool:
                for first in range(1, 100, batch):
                    yield from pool.map(run_until, range(first, min(first + batch, 100)))

        for kill_at, plans, proc in runs():
            where = "killed after step %d" % kill_at
            plan_dir = os.path.join(plans, "t3-feature")
            if proc.returncode == 0:
                break
            self.assertEqual(proc.returncode, 9, proc.stderr.decode())
            if os.path.exists(os.path.join(plan_dir, "plan.json")):
                finished.append(kill_at)
                continue
            with mock.patch.dict(loader.CFG, {"plansDir": plans}):
                self.assertEqual(loader._load_generic(plans), [], where)
            if not os.path.lexists(plan_dir):  # killed after making plans/
                continue
            got = self.files(plan_dir)
            for rel, data in got.items():  # every file written so far is complete
                if rel == "plan.json.tmp":
                    rel, data = "plan.json", json.loads(data)
                    data.pop("generatedAt")
                self.assertEqual(data, expected_plan if rel == "plan.json" else expected[rel], where)
            state = self.tree(plans)
            with self.assertRaises(review_branch.ReviewError) as cm:
                self.build(plans=plans)
            self.assertIn(REFUSED, str(cm.exception), where)
            after = self.tree(plans)
            after["t3-feature"] = state["t3-feature"]
            self.assertEqual(after, state, where)
        self.assertGreater(kill_at, 12)
        # plan.json appears at the link, the last step but one; the last removes the temp name
        self.assertEqual(finished, [kill_at - 2, kill_at - 1], "plan.json appeared before the link")
        got = self.files(plan_dir)
        plan = json.loads(got.pop("plan.json"))
        plan.pop("generatedAt")
        self.assertEqual((got, plan), (expected, expected_plan))
        with mock.patch.dict(loader.CFG, {"plansDir": plans}):
            self.assertEqual([p["id"] for p in loader._load_generic(plans)], ["t3-feature"])
        # a write that fails part way says what is left and how to go on
        plan_dir = os.path.join(self.plans, "t3-feature")
        with mock.patch.object(review_branch, "write_new", side_effect=OSError("disk full")), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("without a plan.json, so the hub ignores it. Use a new --id, or move the folder aside.",
                      str(cm.exception))
        self.assertNotIn("remove", str(cm.exception).lower())
        self.assertFalse(os.path.exists(os.path.join(plan_dir, "plan.json")))

    def test_hostile_repo_config_changes_nothing(self):
        if os.name == "nt":
            self.skipTest("the recording programs are shell scripts")
        # two edited renames (inexact, so diff.renameLimit matters), a file
        # patience diffs as -4 +4 where myers gives -2 +2, then a signed head
        # commit with a non-ASCII subject
        doc = lambda tag: "".join("%s line %d of a renamed file\n" % (tag, i) for i in range(20)).encode()
        self.plumbing_commit("cfg-base", [(b"100644", "blob", doc(b"a"), b"a1.md"),
                                          (b"100644", "blob", doc(b"b"), b"b1.md"),
                                          (b"100644", "blob", b"u1\nc\nc\nc\nu2\n", b"algo.md")])
        parent = self.plumbing_commit("cfg-head", [
            (None, None, None, b"a1.md"), (None, None, None, b"b1.md"),
            (b"100644", "blob", doc(b"a") + b"edited\n", b"a2.md"),
            (b"100644", "blob", doc(b"b") + b"edited\n", b"b2.md"),
            (b"100644", "blob", b"u2\nc\nc\nc\nu1\n", b"algo.md")], parent="cfg-base")
        tree = run_git(self.repo, "rev-parse", "cfg-head^{tree}").strip()
        signed = run_git(self.repo, "hash-object", "-t", "commit", "-w", "--stdin", input=(
            "tree %s\nparent %s\nauthor T <t@example.com> 1700000000 +0000\n"
            "committer T <t@example.com> 1700000000 +0000\n"
            "gpgsig -----BEGIN PGP SIGNATURE-----\n \n ZmFrZQ==\n -----END PGP SIGNATURE-----\n\n"
            "signed café work\n" % (tree, parent)).encode()).strip()
        run_git(self.repo, "update-ref", "refs/heads/cfg-head", signed)
        build = lambda **kw: self.files(self.build(base="cfg-base", head="cfg-head", **kw))
        clean = build(plans=os.path.join(self.tmp, "plans-ref"))
        entries = {e["path"]: e for e in json.loads(clean["plan.json"])["docs"][1:]}
        self.assertEqual([(p, e["status"], e["added"], e["removed"]) for p, e in sorted(entries.items())],
                         [("a2.md", "R", 1, 0), ("algo.md", "M", 2, 2), ("b2.md", "R", 1, 0)])

        marker = os.path.join(self.tmp, "ran.txt")
        tool = os.path.join(self.tmp, "tool.sh")
        with open(tool, "w") as f:
            f.write('#!/bin/sh\necho "$0 $*" >> "%s"\nexit 0\n' % marker)
        os.chmod(tool, 0o755)
        order = os.path.join(self.tmp, "order.txt")
        with open(order, "w") as f:
            f.write("b*\n")
        with open(os.path.join(self.repo, ".git", "info", "attributes"), "w") as f:
            f.write("* diff=fake\n")
        edited = run_git(self.repo, "rev-parse", "cfg-head:a2.md").strip()
        other = run_git(self.repo, "hash-object", "-w", "--stdin", input=b"replaced\n").strip()
        run_git(self.repo, "replace", edited, other)
        for key, value in (("diff.relative", "true"), ("log.showSignature", "true"), ("gpg.program", tool),
                           ("diff.external", tool), ("diff.fake.textconv", tool), ("diff.fake.command", tool),
                           ("diff.renames", "false"), ("diff.renameLimit", "1"), ("diff.noprefix", "true"),
                           ("diff.mnemonicPrefix", "true"), ("diff.srcPrefix", "SRC/"),
                           ("diff.dstPrefix", "DST/"), ("color.ui", "always"), ("color.diff", "always"),
                           ("core.quotePath", "true"), ("diff.algorithm", "patience"),
                           ("diff.orderFile", order), ("i18n.logOutputEncoding", "ISO-8859-1"),
                           ("core.bigFileThreshold", "1"), ("diff.ignoreSubmodules", "all"),
                           ("core.pager", tool), ("pager.log", tool), ("pager.diff", tool)):
            run_git(self.repo, "config", key, value)

        sub = os.path.join(self.repo, "docs")  # --repo at a subfolder, where diff.relative bites
        plain = lambda *a: subprocess.run(["git", "-C", sub, *a], capture_output=True,
                                          env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                                   GIT_CONFIG_NOSYSTEM="1")).stdout
        # the config is live: plain git shows it and runs the programs
        self.assertEqual(plain("diff", "--name-only", "cfg-base", "cfg-head"), b"")
        self.assertIn(b"\xe9", plain("log", "-1", "--no-show-signature", "--format=%s", "cfg-head"))
        self.assertEqual(plain("cat-file", "blob", edited), b"replaced\n")
        self.assertEqual(plain("diff", "--numstat", "--relative=", "cfg-base", "cfg-head").split(b"\n")[:2],
                         [b"-\t-\tb1.md", b"-\t-\tb2.md"])
        if os.path.exists(marker):
            os.unlink(marker)
        plain("log", "-1", "cfg-head")
        plain("diff", "--relative=", "cfg-base", "cfg-head")
        plain("diff", "--relative=", "--no-ext-diff", "cfg-base", "cfg-head")
        with open(marker) as f:
            ran = f.read()
        self.assertIn("--verify", ran)
        self.assertIn("algo.md", ran)  # the external diff and textconv
        os.unlink(marker)

        state = self.repo_state()
        hostile = build(repo=sub)
        self.assertEqual(state, self.repo_state())
        self.assertFalse(os.path.exists(marker), "the generator ran a configured program")
        for files in (clean, hostile):
            plan = json.loads(files["plan.json"])
            plan.pop("generatedAt")
            files["plan.json"] = plan
        self.assertEqual(hostile, clean)
        self.assertIn("signed café work", hostile["summary.md"].decode())

    def test_cli_heads_branches_file_and_id(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self._cli_checks()
        self.assertIn("site-refresh", out.getvalue())
        self.assertIn("'nope' is not exactly one commit", err.getvalue())

    def _cli_checks(self):
        branches = os.path.join(self.tmp, "branches.txt")
        with open(branches, "w") as f:
            f.write("# heads\nt3/feature https://github.com/o/r/pull/9\n\n")
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--branches", branches,
                                 "--plans", self.plans])
        self.assertEqual(rc, 0)
        self.assertEqual(self.load(os.path.join(self.plans, "t3-feature"))["review"]["pr"],
                         "https://github.com/o/r/pull/9")
        run_git(self.repo, "branch", "fresh", "t3/feature")
        self.write_file(self.tmp, "branches.txt", "t3/feature\nfresh\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--branches", branches,
                                                 "--plans", self.plans]), 0)
        self.assertEqual([line.split()[0] for line in out.getvalue().splitlines()], ["refreshed", "created"])
        moved = os.path.join(self.tmp, "earlier-checkout")
        existing = os.path.join(self.plans, "fresh")
        plan = self.load(existing)
        plan["review"].update(repo=moved, commonDir=os.path.join(moved, ".git"))
        self.write_file(existing, "plan.json", json.dumps(plan))
        self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--branches", branches,
                                             "--plans", self.plans, "--from-repo", moved]), 0)
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--head",
                                 "t3/feature=https://github.com/o/r/pull/10", "--plans", self.plans,
                                 "--id", "site-refresh"])
        self.assertEqual(rc, 0)
        plan = self.load(os.path.join(self.plans, "site-refresh"))
        self.assertEqual((plan["id"], plan["title"], plan["review"]["pr"]),
                         ("site-refresh", "Review: t3/feature", "https://github.com/o/r/pull/10"))
        self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--head", "nope",
                                             "--plans", self.plans]), 1)
        self.assertEqual(review_branch.parse_head("a=b=https://x/y"), ("a=b", "https://x/y"))
        self.assertEqual(review_branch.parse_head("weird=name"), ("weird=name", None))

    def test_repo_path_that_is_not_utf8_is_refused(self):
        # git's answer is replaced, because APFS will not create such a folder
        real_run = subprocess.run

        def fake(cmd, **kw):
            proc = real_run(cmd, **kw)
            if "--show-toplevel" in cmd:
                proc.stdout = b"/srv/r\xe9po\n"
            return proc

        with mock.patch.object(review_branch.subprocess, "run", fake), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("not valid UTF-8", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))

    def test_non_utf8_names_are_refused(self):
        # a deleted name and a different added name that would both read as "x\ufffd.md"
        self.plumbing_commit("nu-base", [(b"100644", "blob", b"old\n", b"x\xe9.md")])
        self.plumbing_commit("nu-head", [(None, None, None, b"x\xe9.md"),
                                         (b"100644", "blob", b"new\nlines\n", b"x\xe8.md")], parent="nu-base")
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(base="nu-base", head="nu-head")
        self.assertIn("not valid UTF-8", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "nu-head")))

    def test_partial_clone_is_never_fetched_from(self):
        run_git(self.repo, "config", "uploadpack.allowFilter", "true")
        clone = os.path.join(self.tmp, "partial")
        run_git(self.tmp, "clone", "-q", "--no-local", "--filter=blob:none", "--no-checkout",
                "file://" + self.repo, clone)
        run_git(clone, "branch", "t3/feature", "origin/t3/feature")
        objects = lambda: self.tree(os.path.join(clone, ".git", "objects"))
        state = objects()
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(repo=clone, base="origin/main")
        self.assertIn("partial clone", str(cm.exception))
        self.assertIn("fetch", str(cm.exception))
        self.assertEqual(objects(), state, "the generator fetched objects")
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))
        # a git that ignores GIT_NO_LAZY_FETCH (before 2.45.1) still cannot
        # fetch: GIT_ALLOW_PROTOCOL is set and empty, so no transport is allowed
        env = {k: v for k, v in review_branch.GIT_ENV.items() if k != "GIT_NO_LAZY_FETCH"}
        with mock.patch.object(review_branch, "GIT_ENV", env):
            with self.assertRaises(review_branch.ReviewError):
                self.build(repo=clone, base="origin/main")
        self.assertEqual(objects(), state, "the generator fetched objects")
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))

    def test_awkward_filenames(self):
        self.plumbing_commit("odd", [
            (b"100644", "blob", b"# Tab\n\ntext\n", b"tab\there.md")])
        plan_dir = self.build(head="odd")
        entries = {e["path"]: e for e in self.load(plan_dir)["docs"][1:]}
        self.assertEqual(entries["tab\there.md"]["status"], "A")
        self.assertEqual(self.snap(plan_dir, "tab\there.md"), "# Tab\n\ntext\n")
        summary = self.read(plan_dir, "summary.md")
        self.assertRegex(summary, r'(?m)^A \+3 −0 +"tab\\x09here\.md"$')
        self.assertNotIn("\t", summary)
        # names that would land on one file on APFS are refused
        nfc, nfd = "café.md".encode(), "cafe\u0301.md".encode()
        inner = run_git(self.repo, "mktree", input=("100644 blob %s\tb.md\n" % run_git(
            self.repo, "hash-object", "-w", "--stdin", input=b"two\n").strip()).encode()).strip()
        two = lambda name: (b"100644", "blob", b"two\n", name)
        for first, second in ((nfc, two(nfd)), (nfc, two("CAFÉ.md".encode())),
                              (b"x\xe9.md", two(b"x\xe8.md")),  # not UTF-8: refused
                              (nfc, (b"040000", "tree", inner, "Café.md".encode()))):
            self.plumbing_commit("alias", [(b"100644", "blob", b"one\n", first), second])
            with self.assertRaises(review_branch.ReviewError, msg=repr(second[3])):
                self.build(head="alias")
            self.assertFalse(os.path.exists(os.path.join(self.plans, "alias")))

    def test_gitlink_and_mode_changes_are_listed(self):
        run_git(self.repo, "config", "diff.ignoreSubmodules", "all")
        main_sha = run_git(self.repo, "rev-parse", "main").strip()
        feature_sha = run_git(self.repo, "rev-parse", "t3/feature").strip()
        script = b"#!/bin/sh\necho hi\n"
        self.plumbing_commit("gl-base", [(b"160000", "commit", main_sha, b"sub"),
                                         (b"100644", "blob", script, b"run.sh")])
        self.plumbing_commit("gl-head", [(b"160000", "commit", feature_sha, b"sub"),
                                         (b"100755", "blob", script, b"run.sh")], parent="gl-base")
        plan_dir = self.build(base="gl-base", head="gl-head")
        entries = {e["path"]: e for e in self.load(plan_dir)["docs"][1:]}
        self.assertEqual((entries["sub"]["status"], entries["sub"]["oldMode"], entries["sub"]["newMode"]),
                         ("binary", "160000", "160000"))
        self.assertEqual((entries["run.sh"]["status"], entries["run.sh"]["oldMode"], entries["run.sh"]["newMode"]),
                         ("M", "100644", "100755"))

    def test_binary_blobs_are_not_read(self):
        calls = []
        real = review_branch.blob

        def spy(*args):
            calls.append(args)
            return real(*args)

        with mock.patch.object(review_branch, "blob", spy):
            self.build()
        ids = {run_git(self.repo, "rev-parse", ref + ":img.bin").strip() for ref in ("main", "t3/feature")}
        self.assertTrue(calls)
        for args in calls:
            self.assertFalse(ids & set(args) or "img.bin" in args, args)

    def test_cli_pr_flag(self):
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--head", "t3/feature",
                                 "--pr", "https://github.com/o/r/pull/17", "--plans", self.plans])
        self.assertEqual(rc, 0)
        self.assertEqual(self.load(os.path.join(self.plans, "t3-feature"))["review"]["pr"],
                         "https://github.com/o/r/pull/17")
        for extra in (["--head", "t3/feature=https://x.test/1", "--pr", "https://x.test/2"],
                      ["--head", "a", "--head", "b", "--pr", "https://x.test/3"],
                      ["--head", "t3/feature", "--title", "Gone"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                review_branch.main(["--repo", self.repo, "--base", "main", "--plans", self.plans] + extra)


    # ─── final fix list (items 1–6) ──────────────────────────────────────────

    def other_repo(self):
        """A second repository with the same branch names and different content."""
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        run_git(other, "init", "-q", "-b", "main")
        for msg, data in (("other base", "other\n"), ("other feature", "other, edited\n")):
            with open(os.path.join(other, "edit.md"), "w") as f:
                f.write(data)
            run_git(other, "add", "-A")
            run_git(other, "commit", "-q", "-m", msg)
            if msg == "other base":
                run_git(other, "checkout", "-q", "-b", "t3/feature")
        return other

    def test_inherited_git_environment_is_ignored(self):
        other = self.other_repo()
        git_dir = os.path.join(other, ".git")
        hostile = {"GIT_DIR": git_dir, "GIT_WORK_TREE": other, "GIT_INDEX_FILE": os.path.join(git_dir, "index"),
                   "GIT_OBJECT_DIRECTORY": os.path.join(git_dir, "objects"), "GIT_COMMON_DIR": git_dir,
                   "GIT_NAMESPACE": "elsewhere", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "diff.relative",
                   "GIT_CONFIG_VALUE_0": "true"}
        mine = run_git(self.repo, "rev-parse", "t3/feature").strip()
        # positive control: plain git in --repo with this environment reads the other repository
        theirs = subprocess.run(["git", "-C", self.repo, "rev-parse", "t3/feature"], capture_output=True,
                                env=dict(os.environ, **hostile)).stdout.decode().strip()
        self.assertNotEqual(theirs, mine)
        with mock.patch.dict(os.environ, hostile):
            plan_dir = self.build()
        plan = self.load(plan_dir)
        self.assertEqual((plan["review"]["headSha"], plan["review"]["repo"]), (mine, self.repo))
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
        self.assertEqual(len(plan["docs"]), 6)

    def test_tracing_never_writes_into_the_repository(self):
        git_dir = os.path.join(self.repo, ".git")
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, "xdg"))
        with open(os.path.join(home, ".gitconfig"), "w") as f:
            f.write("[trace2]\n\tnormalTarget = %s\n\tperfTarget = %s\n\teventTarget = %s\n" % tuple(
                os.path.join(git_dir, n) for n in ("t2-normal.log", "t2-perf.log", "t2-event.log")))
        env = {"HOME": home, "XDG_CONFIG_HOME": os.path.join(home, "xdg"),
               "GIT_TRACE": os.path.join(git_dir, "trace.log"),
               "GIT_TRACE_PERFORMANCE": os.path.join(git_dir, "perf.log")}
        names = lambda: sorted(os.listdir(git_dir))
        before = names()
        # positive control: plain git with this environment and global config writes every log
        subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, check=True,
                       env=dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **env))
        logs = sorted(set(names()) - set(before))
        self.assertEqual(logs, ["perf.log", "t2-event.log", "t2-normal.log", "t2-perf.log", "trace.log"])
        for name in logs:
            os.unlink(os.path.join(git_dir, name))
        with mock.patch.dict(os.environ, env):
            self.build()
        self.assertEqual(names(), before, "the generator wrote a trace log inside .git")

    def test_shallow_or_grafted_history_is_refused(self):
        # a grafts file makes the feature commit a child of main's tip, which
        # moves the merge-base and the before bytes; replace refs are off, grafts are not
        feature = run_git(self.repo, "rev-parse", "t3/feature").strip()
        grafts = os.path.join(self.repo, ".git", "info", "grafts")
        with open(grafts, "w") as f:
            f.write("%s %s\n" % (feature, run_git(self.repo, "rev-parse", "main").strip()))
        plain = subprocess.run(["git", "-C", self.repo, "--no-replace-objects", "merge-base", "main", "t3/feature"],
                               capture_output=True).stdout.decode().strip()
        self.assertEqual(plain, run_git(self.repo, "rev-parse", "main").strip(), "the grafts file is live")
        state = self.tree(os.path.join(self.repo, ".git"))
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("grafts file", str(cm.exception))
        self.assertIn(grafts, str(cm.exception))
        self.assertFalse(os.path.lexists(self.plans))
        self.assertEqual(self.tree(os.path.join(self.repo, ".git")), state)
        os.unlink(grafts)
        # a shallow clone: its history is cut short
        clone = os.path.join(self.tmp, "shallow")
        run_git(self.tmp, "clone", "-q", "--depth", "1", "--no-single-branch", "--no-checkout",
                "file://" + self.repo, clone)
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(repo=clone, base="origin/main", head="origin/t3/feature")
        self.assertIn("shallow repository", str(cm.exception))
        self.assertIn("fetch --unshallow", str(cm.exception))
        self.assertFalse(os.path.lexists(self.plans))

    def test_plans_inside_git_storage_is_refused(self):
        git_dir = os.path.join(self.repo, ".git")
        objects = os.path.join(git_dir, "objects")
        links = {}
        for name, target in (("to-objects", objects), ("to-git", git_dir)):
            links[name] = os.path.join(self.tmp, name)
            os.symlink(target, links[name])
        cases = [links["to-objects"], os.path.join(links["to-objects"], "new", "deeper"), links["to-git"],
                 os.path.join(git_dir, "plans")]
        if os.path.isdir(os.path.join(self.repo, ".GIT")):  # a case-insensitive file system
            cases.append(os.path.join(self.repo, ".GIT", "objects"))
        state = self.tree(git_dir)
        for plans in cases:
            with self.assertRaises(review_branch.ReviewError, msg=plans) as cm:
                self.build(plans=plans)
            self.assertIn("inside the repository's git storage", str(cm.exception))
            self.assertEqual(self.tree(git_dir), state, plans)
        # the work tree outside .git is fine, the usual review-hub/plans
        plan_dir = self.build(plans=os.path.join(self.repo, "review-hub", "plans"))
        self.assertTrue(os.path.isfile(os.path.join(plan_dir, "plan.json")))

    def test_alternates_are_refused_unparsed(self):
        # git clone --shared borrows the source's objects through objects/info/alternates
        shared = os.path.join(self.tmp, "shared")
        run_git(self.tmp, "clone", "-q", "--shared", "--no-checkout", self.repo, shared)
        alternates = os.path.join(shared, ".git", "objects", "info", "alternates")
        self.assertTrue(os.path.getsize(alternates))
        # any content is refused, whatever git would make of it: comments only,
        # a quoted CRLF line, and what --shared wrote
        for content in (b"# nothing but a comment\n", b'"%s"\r\n' % os.fsencode(self.repo), None):
            if content is not None:
                with open(alternates, "wb") as f:
                    f.write(content)
            state = {d: self.tree(d) for d in (os.path.join(shared, ".git"), os.path.join(self.repo, ".git"))}
            with self.assertRaises(review_branch.ReviewError, msg=content) as cm:
                self.build(repo=shared, base="origin/main", head="origin/t3/feature")
            self.assertIn("does not support alternates", str(cm.exception))
            self.assertIn(alternates, str(cm.exception))
            self.assertIn("git clone --no-local", str(cm.exception))
            self.assertFalse(os.path.lexists(self.plans))
            self.assertEqual({d: self.tree(d) for d in state}, state)
        # an empty file borrows nothing, and the clone the message suggests works
        open(os.path.join(self.repo, ".git", "objects", "info", "alternates"), "wb").close()
        self.assertTrue(os.path.isfile(os.path.join(self.build(plan_id="empty"), "plan.json")))
        own = os.path.join(self.tmp, "own")
        run_git(self.tmp, "clone", "-q", "--shared", "--no-checkout", self.repo, shared + "2")
        run_git(self.tmp, "clone", "-q", "--no-local", "--mirror", shared + "2", own)
        self.assertFalse(os.path.lexists(os.path.join(own, "objects", "info", "alternates")))
        self.assertTrue(os.path.isfile(os.path.join(
            self.build(repo=own, base="origin/main", head="origin/t3/feature", plan_id="own"), "plan.json")))

    def test_plan_json_that_appears_during_the_run_is_never_replaced(self):
        plan_dir = os.path.join(self.plans, "t3-feature")
        theirs = b'{"id": "t3-feature", "title": "Hand-written", "docs": []}\n'
        real = review_branch.write_new

        def racing(path, data):
            real(path, data)
            if path.endswith("plan.json.tmp"):
                with open(os.path.join(plan_dir, "plan.json"), "xb") as f:
                    f.write(theirs)

        with mock.patch.object(review_branch, "write_new", racing), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        msg = str(cm.exception)
        tmp = os.path.join(plan_dir, "plan.json.tmp")
        self.assertIn("left untouched", msg)
        self.assertIn(tmp, msg)
        self.assertIn("Use a new --id", msg)
        self.assertNotIn("remove", msg.lower())
        self.assertNotIn("delete", msg.lower())
        self.assertEqual(self.read(plan_dir, "plan.json", "rb"), theirs)
        self.assertEqual(json.loads(self.read(plan_dir, "plan.json.tmp"))["kind"], "review")
        # where hard links fail (outside Windows), the run refuses rather than replace
        if os.name != "nt":
            shutil.rmtree(self.plans)
            with mock.patch("os.link", side_effect=OSError(1, "Operation not permitted")), \
                    self.assertRaises(review_branch.ReviewError) as cm:
                self.build()
            self.assertIn("hard links failed", str(cm.exception))
            self.assertIn(tmp, str(cm.exception))
            self.assertFalse(os.path.lexists(os.path.join(plan_dir, "plan.json")))
            self.assertTrue(os.path.isfile(tmp))

    def test_the_hub_page_of_a_generated_plan_shows_its_summary_and_files(self):
        self.build()
        with mock.patch.dict(loader.CFG, {"plansDir": self.plans, "stateDir": os.path.join(self.tmp, "state")}):
            plans = loader._load_generic(self.plans)
            page = pages.render_plan(plans[0], plans, "")
            files = [d["path"] for d in plans[0]["docs"] if isinstance(d, dict)]
        self.assertIn("Review summary", page)
        self.assertIn("&quot;t3/feature&quot; at ", page)
        self.assertEqual(page.count("class='spec-section card'"), 1)
        self.assertEqual(page.count("class='spec-section card rf'"), len(files))
        self.assertIn("class='rv'", page)

    def test_a_rerun_that_leaves_a_file_unchanged_keeps_its_note_roots(self):
        # a note anchors to its root's key and text: a re-run that changes another file keeps both
        def files():
            with mock.patch.dict(loader.CFG, {"plansDir": self.plans, "stateDir": os.path.join(self.tmp, "state")}):
                plans = loader._load_generic(self.plans)
                page = pages.render_plan(plans[0], plans, "")
            return {path: re.search(r"<summary>%s .*?</details>" % re.escape(path), page, re.S).group(0)
                    for path in ("edit.md", "added.md")}
        self.build(plan_id="rev")
        first = files()
        self.assertIn("data-srckey='rev#b:edit.md'", first["edit.md"])
        self.assertIn("data-srckey='rev#a:edit.md'", first["edit.md"])
        shutil.move(os.path.join(self.plans, "rev"), os.path.join(self.tmp, "rev-old"))
        run_git(self.repo, "checkout", "-q", "t3/feature")
        self.write("added.md", "new file, edited again\n")
        self.commit("more work")
        run_git(self.repo, "checkout", "-q", "main")
        self.build(plan_id="rev")
        second = files()
        self.assertEqual(second["edit.md"], first["edit.md"])
        self.assertNotEqual(second["added.md"], first["added.md"])

    def test_quote_is_one_unambiguous_line(self):
        q = review_branch.quote
        self.assertEqual(q('a"b\\c d'), '"a\\"b\\\\c d"')
        self.assertEqual(q("\t\r\x85\u2028\u2029\x0b\x0c\x1c"), '"\\x09\\x0d\\x85\\u2028\\u2029\\x0b\\x0c\\x1c"')
        self.assertEqual(q("\u00a0\u3000\u200b\u202e\U000e0001"), '"\\xa0\\u3000\\u200b\\u202e\\U000e0001"')
        # a name shows printable ASCII only, as git shows paths by default
        self.assertEqual(q("caf\u00e9 *[x]* `y` ~~~"), '"caf\\xe9 *[x]* `y` ~~~"')
        self.assertEqual(q("a\u034f.txt"), '"a\\u034f.txt"')
        # prose keeps letters and marks, and still escapes what could hide or break a line
        self.assertEqual(q("caf\u00e9\u0301 \u202e\u200b\u00a0\t", prose=True), '"caf\u00e9\u0301 \\u202e\\u200b\\xa0\\x09"')
        # every line separator Python's splitlines() knows (the hub splits on them) is escaped
        seps = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
        for prose in (False, True):
            self.assertEqual(len(q(seps + "x", prose=prose).splitlines()), 1)
        texts = [" a", "a", "a ", "\u00a0a", "\\x20a", '"a', "\\", "\\\\", "a\u200b", "\u202ea", "a\u034f",
                 "\u00e9", "e\u0301", "\u0430", "\u3164a", "a\ufe0f"]
        self.assertEqual(len({q(t) for t in texts}), len(texts), "two different names look the same")
        self.assertTrue(all(" " <= c <= "~" for t in texts for c in q(t)))

    def test_branch_text_in_summary_renders_literally(self):
        names = [b"[l](javascript:alert(1)).md", b"![i](https:x.png).md", b"**b** `c` <i>.md", b"a|b.md",
                 b"```x.md", b"leading.txt", b" leading.txt", b"\xc2\xa0leading.txt", b"\xe2\x80\xaetxt.md",
                 b"a.txt", b"a\xcd\x8f.txt"]  # U+034F COMBINING GRAPHEME JOINER is invisible
        subject = ("[x](javascript:alert(1)) ![i](https://e.test/i.png) **bold** `code` <b>x</b> | \\*lit\\* "
                   "``` ~~~ \u2028- after sep")
        head = "t3/<a>|`c`!"
        sha = self.plumbing_commit(head, [(b"100644", "blob", b"x\n", n) for n in names], msg=subject)
        pr = "https://x.test/p)[y](javascript:alert(1))"
        plan_dir = self.build(head=head, pr=pr, plan_id="hostile")
        summary = self.read(plan_dir, "summary.md")
        self.assertEqual(self.load(plan_dir)["review"]["headSha"], sha)
        page = markdown.md_to_html(summary)
        tags = {t for t in re.findall(r"</?([a-z0-9]+)", page) if not re.fullmatch(r"h[1-6]", t)}
        self.assertEqual(tags, {"p", "pre", "code"}, "only the generator's own markup")
        blocks = [html_text(b).split("\n") for b in re.findall(r"<pre[^>]*><code>(.*?)</code></pre>", page, re.S)]
        self.assertEqual([len(b) for b in blocks], [5, 1, len(names)], "one line per entry, no fence closed early")
        q = review_branch.quote
        self.assertEqual(blocks[0][1], "head         %s at %s" % (q(head), sha[:12]))
        self.assertEqual(blocks[0][4], "pull request %s" % q(pr))
        self.assertEqual(blocks[1], ["%s %s" % (sha[:12], q(subject, prose=True))])
        self.assertIn('\\u2028- after sep"', blocks[1][0], "the whole subject, as written")
        shown = [line[line.index('"'):] for line in blocks[2]]
        self.assertEqual(sorted(shown), sorted(q(n.decode()) for n in names))
        self.assertIn('"\\xa0leading.txt"', shown)
        self.assertIn('"\\u202etxt.md"', shown)
        self.assertIn('"a\\u034f.txt"', shown)
        self.assertEqual(len(set(shown)), len(names), "names that differ look different")

    def test_a_head_is_used_exactly_as_given(self):
        # str.strip() and split() would also remove U+00A0, which a ref name may start with
        nbsp = " t3/feature"
        sha = self.plumbing_commit(nbsp, [(b"100644", "blob", b"other\n", b"other.md")])
        self.assertNotEqual(sha, run_git(self.repo, "rev-parse", "t3/feature").strip())
        branches = os.path.join(self.tmp, "branches.txt")
        with open(branches, "w", encoding="utf-8") as f:
            f.write("# heads\n%s https://x.test/3\n" % nbsp)
        runs = [("a", ["--head", nbsp]), ("b", ["--head", nbsp + "=https://x.test/2"]), ("c", ["--branches", branches])]
        for plan_id, args in runs:
            argv = ["--repo", self.repo, "--base", "main", "--plans", self.plans, "--id", plan_id] + args
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(review_branch.main(argv), 0, err.getvalue())
            review = self.load(os.path.join(self.plans, plan_id))["review"]
            self.assertEqual((review["head"], review["headSha"]), (nbsp, sha), args)
        # a byte-order mark opens the file, not the first ref; U+FEFF + "t3/feature" is another branch
        self.plumbing_commit("﻿t3/feature", [(b"100644", "blob", b"bom\n", b"bom.md")])
        with open(branches, "w", encoding="utf-8-sig", newline="") as f:
            f.write("t3/feature\r\n")
        self.assertEqual(review_branch.read_branches(branches), [("t3/feature", None)])

    def test_an_ambiguous_ref_is_refused(self):
        # a tag and a branch both named t3/feature: git would pick the tag and only warn
        tag_sha = run_git(self.repo, "rev-parse", "main").strip()
        run_git(self.repo, "update-ref", "refs/tags/t3/feature", tag_sha)
        run_git(self.repo, "config", "core.warnAmbiguousRefs", "false")  # cannot switch the check off
        for kw in ({"head": "t3/feature"}, {"head": "refs/heads/t3/feature", "base": "t3/feature"}):
            with self.assertRaises(review_branch.ReviewError, msg=kw) as cm:
                self.build(plan_id="amb", **kw)
            self.assertIn("ambiguous", str(cm.exception))
            self.assertIn("refs/heads/<name>", str(cm.exception))
            self.assertFalse(os.path.lexists(self.plans))
        plan_dir = self.build(head="refs/heads/t3/feature", plan_id="full")
        self.assertEqual(self.load(plan_dir)["review"]["headSha"],
                         run_git(self.repo, "rev-parse", "refs/heads/t3/feature").strip())

    def test_hub_fields_show_names_escaped(self):
        # title, tagline and branch are HTML text in the hub: a look-alike ref must not match another
        head = "t3/feature͏"
        self.plumbing_commit(head, [(b"100644", "blob", b"x\n", b"x.md")])
        plan = self.load(self.build(head=head, plan_id="lookalike"))
        self.assertEqual(plan["title"], "Review: t3/feature\\u034f")
        self.assertEqual(plan["branch"], "t3/feature\\u034f")
        self.assertIn("t3/feature\\u034f against main.", plan["tagline"])
        self.assertEqual(plan["review"]["head"], head, "the exact ref is kept")
        self.assertEqual(review_branch.label(":/a  b"), ":/a\\x20\\x20b")
        self.assertNotEqual(review_branch.label("a\\x20"), review_branch.label("a "))


def html_text(page):
    """page with its tags removed and entities decoded."""
    import html
    return html.unescape(re.sub(r"<[^>]+>", "", page))


if __name__ == "__main__":
    unittest.main()
