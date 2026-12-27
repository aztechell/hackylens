"""Show readable Q9 TEXT next to its UART bytes in a PPA-09 log or trace.

    python tools/ppa09_uart.py run.log
    python tools/ppa09_uart.py sen-bundle/traces/k210-resource-budgets.jsonl
    python -m conformance.adapters.k210.resource_collect ... | python tools/ppa09_uart.py
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys


# The Q9 probe only emits TEXT for outputs shorter than 256 bytes.
TEXT = re.compile(r"(?<!\S)Q9 TEXT ((?:[0-9a-fA-F]{2}){1,255})\.(?=\s|$)")


def annotate(line: str) -> str:
    def decode(match: re.Match) -> str:
        text = bytes.fromhex(match[1]).decode("utf-8", errors="backslashreplace").rstrip("\r\n")
        if text.startswith("Traceback (most recent call last):"):
            text = text.split("\n")[-1]
        # Keep the console on one line even for arbitrary script output.
        return f"{match[0]} {text!r}"

    return TEXT.sub(decode, line)


def trace_rows(record: dict):
    if not isinstance(record, dict) or record.get("event") != "resource_budgets":
        raise ValueError("expected a PPA-09 resource_budgets record")
    for step in record["steps"]:
        if step["command"] != "READ":
            continue
        rows = step["rows"]
        run = next((row.split()[2] for row in rows if re.match(r"Q9 STATUS \d+\b", row)), "?")
        for row in rows:
            if row.startswith("Q9 TEXT "):
                yield f"{record['board']} run={run} {row}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", type=Path, help="UART log, JSON or JSONL. Reads stdin by default.")
    args = parser.parse_args()
    if not args.files:
        for line in sys.stdin:
            print(annotate(line), end="", flush=True)
        return 0

    for path in args.files:
        try:
            with path.open(encoding="utf-8-sig") as stream:
                suffix = path.suffix.lower()
                if suffix == ".json":
                    records = [json.load(stream)]
                elif suffix == ".jsonl":
                    records = (json.loads(line) for line in stream if line.strip())
                else:
                    for line in stream:
                        print(annotate(line), end="")
                    continue
                for record in records:
                    for row in trace_rows(record):
                        print(annotate(row))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            parser.error(f"{path}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
