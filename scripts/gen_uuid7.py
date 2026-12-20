#!/usr/bin/env python3
"""Print a single UUIDv7 (requires Python 3.14+)."""

import sys
import uuid


def main() -> int:
    if not hasattr(uuid, "uuid7"):
        print("Python 3.14+ with uuid.uuid7() is required.", file=sys.stderr)
        return 1
    print(uuid.uuid7())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
