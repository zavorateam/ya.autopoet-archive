#!/usr/bin/env python3
"""Disabled legacy renamer; corpus filenames are stable provenance identifiers."""
import sys


if __name__ == "__main__":
    print(
        "rename_files.py is disabled. Create a new manifest record instead of "
        "renaming or rewriting corpus files.",
        file=sys.stderr,
    )
    raise SystemExit(2)
