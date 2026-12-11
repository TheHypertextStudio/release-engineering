#!/usr/bin/env python3
"""Prepare a checkout for development.

Every checkout gets the Python environment and the Swift package dependencies
that the tests need. Nothing here needs an account, a token or package access.
"""

import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def venv_python(root):
    return root / ".venv/bin/python"


def steps(root, python=sys.executable):
    return [
        ("Python environment", [python, "-m", "venv", str(root / ".venv")]),
        ("Python dependencies", [str(venv_python(root)), "-m", "pip", "install", str(root)]),
        ("Swift package dependencies", ["swift", "package", "resolve"]),
    ]


def run(root=ROOT, runner=subprocess.run, out=print):
    root = Path(root)
    for name, argv in steps(root):
        out("Running: " + name)
        if runner(argv, cwd=root).returncode:
            out("Failed: " + name)
            return 1
    return 0


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    raise SystemExit(run())
