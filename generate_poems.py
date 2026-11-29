#!/usr/bin/env python3
"""Deprecated entry point. This repository does not generate new poems."""
import sys


if __name__ == "__main__":
    print(
        "generate_poems.py is deprecated. This project archives and verifies "
        "historical Yandex Autopoet outputs; it does not reimplement the engine.\n"
        "Use: python -m tools.autopoet_corpus validate\n"
        "Use: python -m tools.autopoet_corpus compare\n"
        "Use: python -m tools.autopoet_corpus build",
        file=sys.stderr,
    )
    raise SystemExit(2)
