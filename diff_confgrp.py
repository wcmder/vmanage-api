#!/usr/bin/env python3
import argparse
import csv
import re
from datetime import datetime
from pathlib import Path

RED = "\033[31m"
GREEN = "\033[32m"
RESET = "\033[0m"
ALERT = f"{RED}[ALERT]{RESET}"


DEFAULT_DIRS = [
    Path("conf_groups_csv"),
    Path("output") / "config_groups_csv",
]

KEY_CANDIDATES = [
    "Device ID",
    "System IP",
    "Host Name",
]

DATE_SUFFIX_RE = re.compile(r"^(?P<base>.+)_(?P<stamp>\d{8}|\d{4}-\d{2}-\d{2})\.csv$")


def resolve_input_dir(cli_dir):
    if cli_dir:
        path = Path(cli_dir)
        if not path.exists():
            raise SystemExit(f"[ERROR] Folder not found: {path}")
        return path

    for path in DEFAULT_DIRS:
        if path.exists():
            return path

    raise SystemExit(
        "[ERROR] Could not find a config-group CSV folder. "
        "Checked: conf_groups_csv and output/config_groups_csv"
    )


def list_csv_files(input_dir):
    files = sorted(input_dir.glob("*.csv"))
    if not files:
        raise SystemExit(f"[ERROR] No CSV files found in {input_dir}")
    return files


def prompt_for_file(files, label):
    print(f"\nAvailable files for {label}:")
    for idx, file_path in enumerate(files, start=1):
        print(f"{idx} - {file_path.name}")

    choice = input(f"Select file {label} by number: ").strip()
    try:
        selected = files[int(choice) - 1]
    except Exception:
        raise SystemExit(f"[ERROR] Invalid selection for file {label}.")

    print(f"[INFO] Using file {label}: {selected.name}")
    return selected


def extract_group_name(file_path):
    match = DATE_SUFFIX_RE.match(file_path.name)
    if not match:
        return None
    return match.group("base")


def make_safe_filename(name):
    return re.sub(r"[^A-Za-z0-9._()-]+", "_", name)


def normalize_header(header):
    return (header or "").strip()


def normalize_value(value):
    normalized = "" if value is None else str(value).strip()
    if normalized.lower() in {"true", "false"}:
        return normalized.lower()
    return normalized


def load_csv_as_map(file_path):
    with file_path.open(newline="", encoding="utf-8-sig") as csvfile:
        reader = csv.DictReader(csvfile)
        if not reader.fieldnames:
            raise SystemExit(f"[ERROR] CSV has no header row: {file_path}")

        headers = [normalize_header(h) for h in reader.fieldnames]
        rows = []
        for raw_row in reader:
            row = {normalize_header(k): normalize_value(v) for k, v in raw_row.items()}
            if any(value != "" for value in row.values()):
                rows.append(row)

    key_field = next((field for field in KEY_CANDIDATES if field in headers), None)
    if not key_field:
        key_field = headers[0]

    row_map = {}
    duplicates = []
    for row in rows:
        row_key = row.get(key_field, "")
        if not row_key:
            duplicates.append("<blank key>")
            continue
        if row_key in row_map:
            duplicates.append(row_key)
            continue
        row_map[row_key] = row

    return {
        "headers": headers,
        "key_field": key_field,
        "rows": row_map,
        "duplicates": duplicates,
    }


def compare_csv_data(file_a, file_b, data_a, data_b):
    key_field = data_a["key_field"] if data_a["key_field"] == data_b["key_field"] else None
    if not key_field:
        raise SystemExit(
            f"[ERROR] Could not find a shared row key. "
            f"File A uses '{data_a['key_field']}', file B uses '{data_b['key_field']}'."
        )

    headers_a = set(data_a["headers"])
    headers_b = set(data_b["headers"])
    common_headers = [h for h in data_a["headers"] if h in headers_b]
    only_in_a = [h for h in data_a["headers"] if h not in headers_b]
    only_in_b = [h for h in data_b["headers"] if h not in headers_a]

    keys_a = set(data_a["rows"])
    keys_b = set(data_b["rows"])
    only_rows_a = sorted(keys_a - keys_b)
    only_rows_b = sorted(keys_b - keys_a)

    diffs = []
    for row_key in sorted(keys_a & keys_b):
        row_a = data_a["rows"][row_key]
        row_b = data_b["rows"][row_key]

        for header in common_headers:
            value_a = row_a.get(header, "")
            value_b = row_b.get(header, "")
            if value_a != value_b:
                diffs.append(
                    {
                        "row_key": row_key,
                        "header": header,
                        "value_a": value_a,
                        "value_b": value_b,
                    }
                )

    return {
        "file_a": file_a,
        "file_b": file_b,
        "key_field": key_field,
        "common_headers": common_headers,
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
        "only_rows_a": only_rows_a,
        "only_rows_b": only_rows_b,
        "diffs": diffs,
        "duplicates_a": data_a["duplicates"],
        "duplicates_b": data_b["duplicates"],
    }


def print_summary(result):
    print("\nComparison Summary")
    print("------------------")
    print(f"File A: {result['file_a']}")
    print(f"File B: {result['file_b']}")
    print(f"Row key: {result['key_field']}")
    print(f"File A only headers: {len(result['only_in_a'])}")
    print(f"File B only headers: {len(result['only_in_b'])}")
    print(f"File A only rows: {len(result['only_rows_a'])}")
    print(f"File B only rows: {len(result['only_rows_b'])}")
    print(f"Value differences: {len(result['diffs'])}")

    if result["duplicates_a"]:
        print(f"[WARN] Duplicate or blank keys skipped in file A: {len(result['duplicates_a'])}")
    if result["duplicates_b"]:
        print(f"[WARN] Duplicate or blank keys skipped in file B: {len(result['duplicates_b'])}")

    if result["only_in_a"]:
        print("\nHeaders only in file A:")
        for header in result["only_in_a"]:
            print(f"  - {header}")

    if result["only_in_b"]:
        print("\nHeaders only in file B:")
        for header in result["only_in_b"]:
            print(f"  - {header}")

    if result["only_rows_a"]:
        print("\nRows only in file A:")
        for row_key in result["only_rows_a"][:20]:
            print(f"  - {row_key}")
        if len(result["only_rows_a"]) > 20:
            print(f"  ... and {len(result['only_rows_a']) - 20} more")

    if result["only_rows_b"]:
        print("\nRows only in file B:")
        for row_key in result["only_rows_b"][:20]:
            print(f"  - {row_key}")
        if len(result["only_rows_b"]) > 20:
            print(f"  ... and {len(result['only_rows_b']) - 20} more")

    if result["diffs"]:
        print("\nSample value differences:")
        for diff in result["diffs"][:30]:
            print(
                f"  - {result['key_field']}={diff['row_key']}, "
                f"{RED}{diff['header']}{RESET}, "
                f"A='{diff['value_a']}', B='{diff['value_b']}'"
            )
        if len(result["diffs"]) > 30:
            print(f"  ... and {len(result['diffs']) - 30} more")
    else:
        print("\nNo value differences found across matching rows and headers.")


def write_diff_report(result, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = extract_group_name(Path(result["file_a"])) or Path(result["file_a"]).stem
    safe_base_name = make_safe_filename(base_name)
    report_path = output_dir / f"diff_{safe_base_name}_{now}.txt"

    lines = [
        f"File A: {result['file_a']}",
        f"File B: {result['file_b']}",
        "",
        f"Row key: {result['key_field']}",
        f"File A only headers: {len(result['only_in_a'])}",
        f"File B only headers: {len(result['only_in_b'])}",
        f"File A only rows: {len(result['only_rows_a'])}",
        f"File B only rows: {len(result['only_rows_b'])}",
        f"Value differences: {len(result['diffs'])}",
        "",
    ]

    if result["only_in_a"]:
        lines.append("Headers only in file A:")
        lines.extend(result["only_in_a"])
        lines.append("")

    if result["only_in_b"]:
        lines.append("Headers only in file B:")
        lines.extend(result["only_in_b"])
        lines.append("")

    if result["only_rows_a"]:
        lines.append("Rows only in file A:")
        lines.extend(result["only_rows_a"])
        lines.append("")

    if result["only_rows_b"]:
        lines.append("Rows only in file B:")
        lines.extend(result["only_rows_b"])
        lines.append("")

    if result["diffs"]:
        lines.append("Value differences:")
        for diff in result["diffs"]:
            lines.append(
                f"{result['key_field']}={diff['row_key']} | "
                f"{diff['header']} | "
                f"A='{diff['value_a']}' | "
                f"B='{diff['value_b']}'"
            )
    else:
        lines.append("No value differences found.")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def has_meaningful_differences(result):
    return any(
        [
            result["only_in_a"],
            result["only_in_b"],
            result["only_rows_a"],
            result["only_rows_b"],
            result["diffs"],
        ]
    )


def run_comparison(file_a, file_b):
    data_a = load_csv_as_map(file_a)
    data_b = load_csv_as_map(file_b)
    result = compare_csv_data(file_a.name, file_b.name, data_a, data_b)

    print_summary(result)

    if has_meaningful_differences(result):
        report_path = write_diff_report(result, Path("output"))
        print(f"\n[INFO] Diff report saved: {report_path}")
    else:
        print("\n[INFO] No differences found. No report file created.")

    return result


def run_all_mode(csv_files):
    grouped_files = {}
    pattern_unmatched_files = []
    unmatched_count = 0
    total_pairs = 0
    total_pairs_with_diffs = 0
    total_file_a_only_headers = 0
    total_file_b_only_headers = 0
    total_file_a_only_rows = 0
    total_file_b_only_rows = 0
    total_value_diffs = 0

    for file_path in csv_files:
        group_name = extract_group_name(file_path)
        if not group_name:
            pattern_unmatched_files.append(file_path.name)
            unmatched_count += 1
            continue
        grouped_files.setdefault(group_name, []).append(file_path)

    compared = 0
    for group_name in sorted(grouped_files):
        files = sorted(grouped_files[group_name], key=lambda path: path.name)
        if len(files) != 2:
            print(
                f"{ALERT} Expected 2 files for '{group_name}', found {len(files)}: "
                f"{', '.join(file.name for file in files)}"
            )
            unmatched_count += len(files)
            continue

        compared += 1
        total_pairs += 1
        print("\n" + "=" * 80)
        print(f"[INFO] Auto comparing group: {group_name}")
        result = run_comparison(files[0], files[1])
        total_file_a_only_headers += len(result["only_in_a"])
        total_file_b_only_headers += len(result["only_in_b"])
        total_file_a_only_rows += len(result["only_rows_a"])
        total_file_b_only_rows += len(result["only_rows_b"])
        total_value_diffs += len(result["diffs"])
        if has_meaningful_differences(result):
            total_pairs_with_diffs += 1

    for file_name in pattern_unmatched_files:
        print(f"{ALERT} No matching date-based pair found for file: {file_name}")

    if compared == 0:
        print(f"{ALERT} No matching file pairs found in --all mode.")
        return

    print("\n" + "=" * 80)
    print("Overall Summary")
    print("---------------")
    print(f"Total matched pairs: {total_pairs}")
    if total_pairs_with_diffs > 0:
        print(f"Pairs with differences: {RED}{total_pairs_with_diffs}{RESET}")
    else:
        print(f"Pairs with differences: {GREEN}{total_pairs_with_diffs}{RESET}")
    print(f"Pairs without differences: {GREEN}{total_pairs - total_pairs_with_diffs}{RESET}")
    if unmatched_count > 0:
        print(f"Unmatched files: {RED}{unmatched_count}{RESET}")
    else:
        print(f"Unmatched files: {GREEN}{unmatched_count}{RESET}")


def main():
    parser = argparse.ArgumentParser(
        description="Diff two config-group CSV files by header name and row key"
    )
    parser.add_argument(
        "--dir",
        help="Folder containing config-group CSV files "
             "(default: conf_groups_csv or output/config_groups_csv)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Auto compare file pairs with the same base name before the date suffix",
    )
    args = parser.parse_args()

    input_dir = resolve_input_dir(args.dir)
    csv_files = list_csv_files(input_dir)

    print(f"[INFO] Using folder: {input_dir}")

    if args.all:
        run_all_mode(csv_files)
        return

    file_a = prompt_for_file(csv_files, "A")
    file_b = prompt_for_file(csv_files, "B")

    if file_a == file_b:
        raise SystemExit("[ERROR] File A and file B must be different files.")

    run_comparison(file_a, file_b)


if __name__ == "__main__":
    main()
