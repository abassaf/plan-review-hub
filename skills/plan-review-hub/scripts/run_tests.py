#!/usr/bin/env python3
"""Run every test_*.py next to this file at once, each in its own process.

Interpreter flags are passed on, so `python3 -X dev run_tests.py` checks all of
them that way. Exits 1 if any file fails.
"""
import concurrent.futures
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def run(module):
    cmd = [sys.executable, *subprocess._args_from_interpreter_flags(), "-m", "unittest", module]
    return subprocess.run(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def main():
    modules = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(HERE, "test_*.py")))
    failed = []
    with concurrent.futures.ThreadPoolExecutor(len(modules)) as pool:
        for module, done in zip(modules, pool.map(run, modules)):
            print(f"===== {module}", flush=True)
            sys.stdout.buffer.write(done.stdout)
            sys.stdout.buffer.flush()
            if done.returncode:
                failed.append(module)
    print("FAILED: " + ", ".join(failed) if failed else f"OK: {len(modules)} test files")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
