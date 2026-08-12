#!/usr/bin/env python3
"""
Combine one or more columns from file B into file A based on matching key columns.

Workflow:
1) Pick file A from output/if_info
2) Pick file B from output/if_info
3) Pick one or more match columns from A
4) Pick the corresponding match columns from B (in the same order)
5) Pick one or more source columns from B to copy into A
6) Save merged output as a new CSV in output/if_info
"""

import csv
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Tuple


BASE_DIR = Path(__file__).resolve().parent
IF_INFO_DIR = BASE_DIR / "output" / "if_info"


def list_csv_files(folder: Path) -> List[Path]:
    return sorted([p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".csv"])


def prompt_choice(title: str, options: List[str]) -> int:
    while True:
        print(f"\n{title}")
        for idx, item in enumerate(options, start=1):
            print(f"  {idx}. {item}")
        raw = input("Select number: ").strip()
        if not raw.isdigit():
            print("[WARN] Please enter a valid number.")
            continue
        selected = int(raw)
        if 1 <= selected <= len(options):
            return selected - 1
        print("[WARN] Number out of range.")


def prompt_multi_choice(title: str, options: List[str]) -> List[int]:
    while True:
        print(f"\n{title}")
        for idx, item in enumerate(options, start=1):
            print(f"  {idx}. {item}")
        raw = input("Select number(s), comma-separated: ").strip()
        if not raw:
            print("[WARN] Please enter at least one number.")
            continue

        picked: List[int] = []
        valid = True
        for part in raw.split(","):
            token = part.strip()
            if not token.isdigit():
                valid = False
                break
            selected = int(token)
            if not (1 <= selected <= len(options)):
                valid = False
                break
            idx = selected - 1
            if idx not in picked:
                picked.append(idx)

        if not valid or not picked:
            print("[WARN] Invalid selection. Example: 1,3,5")
            continue

        return picked


def read_csv(path: Path) -> Tuple[List[Dict[str, str]], List[str]]:
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"Missing header row in {path.name}")
        rows = list(reader)
        return rows, reader.fieldnames


def build_key_to_values(
    rows_b: List[Dict[str, str]], key_cols_b: List[str], value_cols_b: List[str]
) -> Tuple[Dict[Tuple[str, ...], Dict[str, str]], Dict[str, int]]:
    mapping: Dict[Tuple[str, ...], Dict[str, str]] = {}
    conflict_counts: Dict[str, int] = {col: 0 for col in value_cols_b}

    for row in rows_b:
        key = tuple((row.get(col) or "").strip() for col in key_cols_b)
        if any(not value for value in key):
            continue

        if key not in mapping:
            mapping[key] = {col: row.get(col, "") for col in value_cols_b}
            continue

        for col in value_cols_b:
            existing = mapping[key].get(col, "")
            incoming = row.get(col, "")
            if existing != incoming:
                conflict_counts[col] += 1

    return mapping, conflict_counts


def main() -> None:
    if not IF_INFO_DIR.exists():
        print(f"[ERROR] Directory not found: {IF_INFO_DIR}")
        return

    files = list_csv_files(IF_INFO_DIR)
    if len(files) < 2:
        print("[ERROR] Need at least 2 CSV files in output/if_info.")
        return

    file_labels = [p.name for p in files]
    idx_a = prompt_choice("Select file A:", file_labels)

    b_candidates = [name for i, name in enumerate(file_labels) if i != idx_a]
    idx_b_local = prompt_choice("Select file B:", b_candidates)
    file_b_name = b_candidates[idx_b_local]

    file_a = files[idx_a]
    file_b = IF_INFO_DIR / file_b_name

    rows_a, headers_a = read_csv(file_a)
    rows_b, headers_b = read_csv(file_b)

    if not rows_a:
        print(f"[ERROR] File A has no data rows: {file_a.name}")
        return
    if not rows_b:
        print(f"[ERROR] File B has no data rows: {file_b.name}")
        return

    key_indexes_a = prompt_multi_choice(
        f"Select match column(s) in {file_a.name} (pair order matters):", headers_a
    )
    key_cols_a = [headers_a[i] for i in key_indexes_a]

    while True:
        key_indexes_b = prompt_multi_choice(
            f"Select {len(key_cols_a)} corresponding match column(s) in {file_b.name} "
            "(same order as A):",
            headers_b,
        )
        if len(key_indexes_b) == len(key_cols_a):
            break
        print(
            f"[WARN] Select exactly {len(key_cols_a)} match column(s) from file B "
            f"to correspond with file A; received {len(key_indexes_b)}."
        )
    key_cols_b = [headers_b[i] for i in key_indexes_b]
    source_indexes = prompt_multi_choice(f"Select source column(s) from {file_b.name} to be merged:", headers_b)
    source_cols_b = [headers_b[i] for i in source_indexes]

    new_col_map: Dict[str, str] = {}
    for source_col in source_cols_b:
        default_new_col = source_col
        new_col_name = input(
            f"New column name in A for B.{source_col} (Enter for '{default_new_col}'): "
        ).strip() or default_new_col
        new_col_map[source_col] = new_col_name

    mapping, conflicts = build_key_to_values(rows_b, key_cols_b, source_cols_b)

    matched_rows = 0
    for row in rows_a:
        key = tuple((row.get(col) or "").strip() for col in key_cols_a)
        if all(key) and key in mapping:
            for source_col in source_cols_b:
                row[new_col_map[source_col]] = mapping[key].get(source_col, "")
            matched_rows += 1
        else:
            for source_col in source_cols_b:
                row[new_col_map[source_col]] = ""

    default_out_name = f"{Path(file_a.name).stem}_combined_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    out_name_input = input(f"Output file name (Enter for '{default_out_name}'): ").strip()
    out_name = out_name_input or default_out_name
    if not out_name.lower().endswith(".csv"):
        out_name = f"{out_name}.csv"
    out_path = IF_INFO_DIR / out_name

    out_headers = headers_a[:]
    for source_col in source_cols_b:
        new_col = new_col_map[source_col]
        if new_col not in out_headers:
            out_headers.append(new_col)

    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=out_headers)
        writer.writeheader()
        writer.writerows(rows_a)

    print("\n[INFO] Merge complete.")
    print(f"[INFO] File A: {file_a.name}")
    print(f"[INFO] File B: {file_b.name}")
    print("[INFO] Match column pairs:")
    for key_col_a, key_col_b in zip(key_cols_a, key_cols_b):
        print(f"       A.{key_col_a} <-> B.{key_col_b}")
    print("[INFO] Copied columns:")
    for source_col in source_cols_b:
        print(f"       B.{source_col} -> A.{new_col_map[source_col]}")
    print(f"[INFO] Rows in A matched: {matched_rows} / {len(rows_a)}")
    print(f"[INFO] Unique keys loaded from B: {len(mapping)}")
    for source_col in source_cols_b:
        if conflicts.get(source_col, 0):
            print(f"[WARN] Conflicting duplicate keys in B skipped for {source_col}: {conflicts[source_col]}")
    print(f"[INFO] Output: {out_path}")

    print("\nDONE\n")


if __name__ == "__main__":
    main()
