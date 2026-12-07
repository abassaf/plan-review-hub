#!/usr/bin/env python3
"""Run every test_*.py next to this file at once, each in its own process, with
test_hub's HttpSmoke class in one more: it takes longer than the rest of that file.

Each process's output is printed as soon as it finishes. Interpreter flags are
passed on, so `python3 -X dev run_tests.py` checks all of them that way; a relative
-X pycache_prefix is read from the caller's folder.
There is no timeout here: the caller sets the overall one (t3-verify or CI).
Exits 1 if any process fails, or if this user's real token folder
(~/.local/state/plan-review-hub, see prh/tokens.py) changed during the run: the tests
point the processes they start at temporary ones (XDG_STATE_HOME, HOME and
LOCALAPPDATA), and so does this runner.
"""
import concurrent.futures
import glob
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APART = {"test_hub": "HttpSmoke"}  # a test class that gets a process of its own
# argv: this folder (put on the path here, as -I and -P leave it out), the module,
# its class that runs apart ("" for none), and "only" for the process that runs it
CHILD = """
import sys, unittest
folder, module, apart, which = sys.argv[1:]
sys.path.insert(0, folder)

class Loader(unittest.TestLoader):
    def loadTestsFromTestCase(self, case):
        if apart and (case.__name__ == apart) != (which == "only"):
            return self.suiteClass()
        return super().loadTestsFromTestCase(case)

unittest.main(module=module, argv=["unittest"], testLoader=Loader())
"""


def interpreter_flags():
    """This interpreter's flags, for the test processes."""
    # Releases differ: 3.13.17 and 3.15.2 pass every -X option on, older ones neither
    # of these two. CPython takes the first of a repeated one, so theirs are dropped.
    flags = []
    for flag in subprocess._args_from_interpreter_flags():
        if flags[-1:] == ["-X"] and flag.split("=")[0] in ("pycache_prefix", "cpu_count"):
            flags.pop()
        else:
            flags.append(flag)
    if sys.pycache_prefix:  # made absolute here: the tests run in another folder
        flags += ["-X", "pycache_prefix=" + os.path.abspath(sys.pycache_prefix)]
    if "cpu_count" in sys._xoptions:
        flags += ["-X", "cpu_count=" + sys._xoptions["cpu_count"]]
    return flags


def run(module, apart, which):
    return subprocess.run([sys.executable, *interpreter_flags(), "-c", CHILD, HERE, module, apart, which],
                          cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def user_folders():
    """This user's real token folders: the default one under the home folder (from
    HOME and from the password database), and the ones XDG_STATE_HOME and
    LOCALAPPDATA name now."""
    homes = {os.path.expanduser("~")}
    try:
        import pwd
        homes.add(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError):
        pass
    folders = {os.path.join(home, ".local", "state", "plan-review-hub") for home in homes}
    for name in ("XDG_STATE_HOME", "LOCALAPPDATA"):
        if os.path.isabs(os.environ.get(name, "")):
            folders.add(os.path.join(os.environ[name], "plan-review-hub"))
    return sorted(folders)


def snapshot(folder):
    """What is in folder, from metadata alone (no file is opened), or None if it is not
    there."""
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return None
    seen = {".": (info.st_mode, info.st_mtime_ns, info.st_ino)}
    for top, dirs, files in os.walk(folder):
        for name in dirs + files:
            path = os.path.join(top, name)
            try:
                info = os.lstat(path)
            except FileNotFoundError:  # removed while this ran
                seen[os.path.relpath(path, folder)] = None
                continue
            seen[os.path.relpath(path, folder)] = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ino)
    return seen


def isolated(scratch):
    """The environment that points the test processes at scratch, not this user's folders."""
    return {"XDG_STATE_HOME": os.path.join(scratch, "state"), "HOME": os.path.join(scratch, "home"),
            "LOCALAPPDATA": os.path.join(scratch, "local")}


def main():
    guarded = {folder: snapshot(folder) for folder in user_folders()}
    scratch = tempfile.mkdtemp(prefix="prh-test-user-")  # for the processes started here
    os.environ.update(isolated(scratch))
    try:
        failed, count = run_all()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    changed = [folder for folder, before in guarded.items() if snapshot(folder) != before]
    for folder in changed:
        print(f"FAILED: {folder} changed during the run; a test reached this user's real "
              "token folder (or a real hub started meanwhile: run again)")
    print("FAILED: " + ", ".join(sorted(failed)) if failed else f"OK: {count} test files")
    return 1 if failed or changed else 0


def run_all():
    modules = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(HERE, "test_*.py")))
    jobs = {}  # label: run's arguments
    for module in modules:
        apart = APART.get(module)
        if apart:
            jobs[f"{module} ({apart})"] = (module, apart, "only")
            jobs[f"{module} (the rest)"] = (module, apart, "rest")
        else:
            jobs[module] = (module, "", "")
    failed = []
    with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool:
        running = {pool.submit(run, *args): label for label, args in jobs.items()}
        for future in concurrent.futures.as_completed(running):
            label, done = running[future], future.result()
            print(f"===== {label}", flush=True)
            sys.stdout.buffer.write(done.stdout)
            sys.stdout.buffer.flush()
            if done.returncode:
                failed.append(label)
    return failed, len(modules)


if __name__ == "__main__":
    sys.exit(main())
