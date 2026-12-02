#!/usr/bin/env python3
"""Minimal CLI smoke test for Bedrock Managed Agents for OpenAI.

Prefer the Web UI (`./run_local.sh`) for day-to-day use.
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from application import bma_agent  # noqa: E402


def main() -> None:
    prompt = " ".join(sys.argv[1:]).strip() or "Hello, how can you help me?"
    try:
        result = bma_agent.run_managed_session(prompt)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print("Hint: run `python installer.py` and ensure Codex CLI is available.", file=sys.stderr)
        sys.exit(1)
    print(result)


if __name__ == "__main__":
    main()
