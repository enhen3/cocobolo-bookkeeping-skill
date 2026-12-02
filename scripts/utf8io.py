"""Restart once in UTF-8 mode.

Windows Python otherwise reads and prints text with a legacy code page, so a
Chinese month report crashes before any number is checked.
"""
import os
import subprocess
import sys


def ensure():
    if sys.flags.utf8_mode:
        return
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    raise SystemExit(subprocess.call([sys.executable, *sys.argv], env=env))
