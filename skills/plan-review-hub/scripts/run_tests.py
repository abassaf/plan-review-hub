#!/usr/bin/env python3
"""Run every test_*.py next to this file at once, each in its own process.

Each file's output is printed as soon as it finishes. Interpreter flags are
passed on, so `python3 -X dev run_tests.py` checks all of them that way.
There is no timeout here: the caller sets the overall one (t3-verify or CI).
Exits 1 if any file fails.
"""
import concurrent.futures
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# puts this folder on the path itself, which -I and -P would otherwise leave out
CHILD = ("import sys, unittest; sys.path.insert(0, sys.argv[1]); "
         "unittest.main(module=sys.argv[2], argv=['unittest'])")


def run(module):
    flags = subprocess._args_from_interpreter_flags()
    if sys.pycache_prefix:  # the one -X option used here that the line above drops
        flags += ["-X", "pycache_prefix=" + sys.pycache_prefix]
    return subprocess.run([sys.executable, *flags, "-c", CHILD, HERE, module], cwd=HERE,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def main():
    modules = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(HERE, "test_*.py")))
    failed = []
    with concurrent.futures.ThreadPoolExecutor(len(modules)) as pool:
        running = {pool.submit(run, module): module for module in modules}
        for future in concurrent.futures.as_completed(running):
            module, done = running[future], future.result()
            print(f"===== {module}", flush=True)
            sys.stdout.buffer.write(done.stdout)
            sys.stdout.buffer.flush()
            if done.returncode:
                failed.append(module)
    print("FAILED: " + ", ".join(sorted(failed)) if failed else f"OK: {len(modules)} test files")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
