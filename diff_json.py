import argparse
import glob
import json
import os
import re
from collections import Counter
from datetime import datetime
from itertools import combinations


OUTPUT_DIR = "output"
IGNORE_LIST = [
    "Uptime-Date",
    "Local Color",
]


def build_ignore_patterns(keys):
    return [
        (re.compile(rf",?\s*{re.escape(key)}:\s*[^,]+"), "")
        for key in keys
    ]


IGNORE_PATTERNS = build_ignore_patterns(IGNORE_LIST)


def list_json_files():
    return sorted(glob.glob(os.path.join(OUTPUT_DIR, "*.json")))


def normalize_line(line, use_ignore_list=True):
    if not isinstance(line, str):
        line = json.dumps(line, sort_keys=True)

    normalized = line
    if use_ignore_list:
        for pattern, replacement in IGNORE_PATTERNS:
            normalized = pattern.sub(replacement, normalized)
        normalized = re.sub(r"\s+,", ",", normalized)
        normalized = re.sub(r",\s*,", ", ", normalized)

    return normalized.strip()


def prompt_for_json_file():
    json_files = list_json_files()
    if not json_files:
        raise SystemExit("[ERROR] No .json files found in output/")

    print("\nAvailable JSON files:")
    for idx, path in enumerate(json_files, start=1):
        print(f"{idx}: {os.path.basename(path)}")

    while True:
        choice = input("\nSelect the JSON file index: ").strip()
        try:
            selected_index = int(choice) - 1
            if 0 <= selected_index < len(json_files):
                return json_files[selected_index]
        except ValueError:
            pass
        print("[WARN] Invalid selection. Enter a valid index from the list.")


def get_key_lines(raw_value):
    if isinstance(raw_value, list):
        return raw_value
    return [raw_value]


def find_unique_raw_lines(raw_lines_a, raw_lines_b, use_ignore_list):
    norm_map_a = {}
    for raw_line in raw_lines_a:
        normalized = normalize_line(raw_line, use_ignore_list=use_ignore_list)
        norm_map_a.setdefault(normalized, []).append(raw_line)

    norm_map_b = {}
    for raw_line in raw_lines_b:
        normalized = normalize_line(raw_line, use_ignore_list=use_ignore_list)
        norm_map_b.setdefault(normalized, []).append(raw_line)

    counter_a = Counter(
        normalize_line(raw_line, use_ignore_list=use_ignore_list)
        for raw_line in raw_lines_a
    )
    counter_b = Counter(
        normalize_line(raw_line, use_ignore_list=use_ignore_list)
        for raw_line in raw_lines_b
    )

    only_a = []
    only_b = []

    for normalized, count in counter_a.items():
        delta = count - counter_b.get(normalized, 0)
        if delta > 0:
            only_a.extend(norm_map_a.get(normalized, [])[:delta])

    for normalized, count in counter_b.items():
        delta = count - counter_a.get(normalized, 0)
        if delta > 0:
            only_b.extend(norm_map_b.get(normalized, [])[:delta])

    return only_a, only_b


def main():
    parser = argparse.ArgumentParser(description="Compare top-level keys inside one JSON file")
    parser.add_argument(
        "-S",
        "--no-skip",
        action="store_true",
        help="Do not apply IGNORE_LIST during line comparison",
    )
    args = parser.parse_args()

    selected_file = prompt_for_json_file()
    use_ignore_list = not args.no_skip

    with open(selected_file, "r") as handle:
        data = json.load(handle)

    if not isinstance(data, dict):
        raise SystemExit("[ERROR] The selected JSON file must contain a top-level object/dict.")

    keys = sorted(data.keys())
    if len(keys) < 2:
        raise SystemExit("[ERROR] Need at least two top-level keys in the JSON file.")

    print(f"\nSelected file: {os.path.basename(selected_file)}")
    print(f"Ignore list: {IGNORE_LIST if use_ignore_list else 'disabled (--no-skip)'}")

    report_lines = [
        f"Selected file: {os.path.basename(selected_file)}",
        f"Ignore list: {IGNORE_LIST if use_ignore_list else 'disabled (--no-skip)'}",
    ]

    found_diff = False
    summary_lines = []
    for key_a, key_b in combinations(keys, 2):
        raw_lines_a = get_key_lines(data.get(key_a, []))
        raw_lines_b = get_key_lines(data.get(key_b, []))
        only_a, only_b = find_unique_raw_lines(raw_lines_a, raw_lines_b, use_ignore_list)

        if not only_a and not only_b:
            continue

        found_diff = True
        header = f"\n========== {key_a} vs {key_b} =========="
        report_lines.append(header)
        summary_lines.append(f"{key_a} vs {key_b}:")
        summary_lines.append(f"\t{len(only_a)} unique in {key_a},")
        summary_lines.append(f"\t{len(only_b)} unique in {key_b}")
        summary_lines.append("")

        if only_a:
            section = f"\nOnly in {key_a}:"
            report_lines.append(section)
            for line in only_a:
                report_lines.append(f"- {line}")

        if only_b:
            section = f"\nOnly in {key_b}:"
            report_lines.append(section)
            for line in only_b:
                report_lines.append(f"- {line}")

    if not found_diff:
        print("\n[INFO] No key-to-key line differences found.")
        return

    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = os.path.splitext(os.path.basename(selected_file))[0]
    report_path = os.path.join(OUTPUT_DIR, f"diff_json_{base_name}_{now}.txt")
    with open(report_path, "w") as handle:
        handle.write("\n".join(report_lines) + "\n")

    print("\nSummary:")
    for line in summary_lines:
        if line == "":
            print()
            continue
        if line.startswith("\t"):
            print(line)
        else:
            print(f"- {line}")
    print(f"\n[INFO] Report saved: {report_path}")


if __name__ == "__main__":
    main()
