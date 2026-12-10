#!/usr/bin/env python3
"""Inject the GoatCounter page-view snippet into generated HTML files."""

from __future__ import annotations

import argparse
import re
from pathlib import Path


VALID_CODE = re.compile(r"^[A-Za-z0-9_-]+$")


def analytics_snippet(code: str) -> str:
    return f"""
  <!-- Privacy-friendly analytics by GoatCounter -->
  <script data-goatcounter="https://{code}.goatcounter.com/count"
          data-goatcounter-settings='{{"allow_local":false}}'
          async src="https://gc.zgo.at/count.js"></script>
"""


def inject(directory: Path, code: str) -> int:
    if not code:
        print("analytics: disabled (GOATCOUNTER_CODE is empty)")
        return 0
    if not VALID_CODE.fullmatch(code):
        raise ValueError("GoatCounter code may only contain letters, numbers, _ and -")
    snippet = analytics_snippet(code)
    changed = 0
    for path in sorted(directory.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        if "data-goatcounter=" in text:
            continue
        if "</body>" not in text:
            print(f"analytics: skipped {path} (no closing body)")
            continue
        path.write_text(
            text.replace("</body>", f"{snippet}</body>", 1),
            encoding="utf-8",
        )
        changed += 1
    print(f"analytics: injected into {changed} HTML files for {code}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--goatcounter-code", default="")
    args = parser.parse_args()
    return inject(args.directory.resolve(), args.goatcounter_code.strip())


if __name__ == "__main__":
    raise SystemExit(main())
