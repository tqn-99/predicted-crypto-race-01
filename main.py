#!/usr/bin/env python3
"""Entrypoint grader predicted-crypto-race-01.

Menyalin PREDICTED.json yang berada di samping file ini ke direktori
output grader (MAKEFUN_OUTPUT_DIR, fallback /output). Tanpa network,
tanpa secret. Repo grader read-only, jadi tidak pernah menulis di
samping entrypoint.
"""

import os
import shutil
import sys


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    os.makedirs(output_dir, exist_ok=True)
    destination = os.path.join(output_dir, "PREDICTED.json")
    shutil.copyfile(source, destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
