#!/usr/bin/env python3
"""Export per-interface fields from saved SD-WAN configurations."""

import argparse
import csv
import re
from datetime import datetime
from pathlib import Path

from output_paths import add_output_argument

# Add future record keys here to include them in the CSV export.
CSV_FIELDS = ["hostname", "interface", "tunnel_group", "source_file"]


def extract_config_fields(config, source_file):
    """Read indented IOS XE sdwan and vEdge vpn 0 tunnel-interface blocks."""
    hostname_match = re.search(r'^\s*(?:hostname|host-name)\s+([^\r\n]+)', config, re.MULTILINE)
    hostname = (
        hostname_match.group(1).strip().strip('"')
        if hostname_match else Path(source_file).name.split("_runningconf_", 1)[0]
    )
    rows = []
    stack = []
    active_row = None
    tunnel_indent = None

    for raw in config.splitlines():
        expanded = raw.expandtabs(8)
        command = expanded.strip()
        if not command:
            continue
        indent = len(expanded) - len(expanded.lstrip())
        if tunnel_indent is not None and indent <= tunnel_indent:
            active_row = None
            tunnel_indent = None
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if command == "!" or command == "exit" or command.startswith("exit-") or command == "end":
            continue

        ancestors = [entry[1] for entry in stack]
        if command == "tunnel-interface" and len(ancestors) >= 2:
            # Require the interface directly inside sdwan or vpn 0, avoiding
            # unrelated group commands (AAA, controller groups, multicast).
            parent, interface = ancestors[-2:]
            if parent in ("sdwan", "vpn 0") and interface.startswith("interface "):
                active_row = {
                    "hostname": hostname,
                    "interface": interface.split(None, 1)[1],
                    "tunnel_group": "",
                    "source_file": Path(source_file).name,
                }
                rows.append(active_row)
                tunnel_indent = indent
        elif active_row is not None and ancestors and ancestors[-1] == "tunnel-interface":
            if command.startswith("group ") or command.startswith("group\t"):
                active_row["tunnel_group"] = " ".join(command.split()[1:])
            elif command == "no group":
                active_row["tunnel_group"] = ""
        stack.append((indent, command))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, default=Path("output/runningconf"),
        metavar="DIRECTORY", help="Saved configuration folder (default: %(default)s)",
    )
    add_output_argument(parser, default_folder="reports")
    args = parser.parse_args()
    if not args.input.is_dir():
        parser.error(f"Configuration folder does not exist: {args.input}")

    rows = []
    failures = 0
    files = sorted(path for path in args.input.iterdir() if path.is_file() and not path.name.startswith('.'))
    for path in files:
        try:
            records = extract_config_fields(path.read_text(encoding="utf-8-sig"), path.name)
        except (OSError, UnicodeError) as error:
            print(f"[WARN] Could not read {path.name}: {error}")
            failures += 1
            continue
        if not records:
            print(f"[WARN] No transport tunnel interfaces found in {path.name}")
        rows.extend(records)

    if not rows:
        print("No transport tunnel interfaces found. No CSV written.")
        return 1
    rows.sort(key=lambda row: (row["hostname"], row["source_file"], row["interface"]))
    args.out.mkdir(parents=True, exist_ok=True)
    filename = args.out / f"config_fields_{datetime.now():%Y%m%d_%H%M%S}.csv"
    with filename.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {len(rows)} interface rows from {len(files)} files to {filename}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
