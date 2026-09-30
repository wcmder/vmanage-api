import json
import os
import glob
import shutil
import argparse
from output_paths import output_subfolder
from datetime import datetime
import re
from collections import Counter


# Case sensitive
DROP_KEYS = [
    "Uptime-Date",
    "Uptime"
]


def _build_drop_patterns(keys):
    return [
        (re.compile(rf",?\s*{re.escape(key)}:\s*[^,]+"), "")
        for key in keys
    ]


DROP_PATTERNS = _build_drop_patterns(DROP_KEYS)

def list_json_files(prefix, output_dir="output"):
    return sorted(glob.glob(os.path.join(output_dir, f"{prefix}_*.json")), reverse=True)


def extract_snapshot_id(file_path):
    base = os.path.basename(file_path)
    name = base[4:] if base.startswith("pre_") else base[5:] if base.startswith("post_") else base
    name = name.rsplit(".", 1)[0]
    match = re.match(r"(.+)_\d{8}_\d{4,6}$", name)
    if match:
        return match.group(1)
    return name

def normalize_route(route, skip_site_id=False, skip_hostname=False, skip_invalid=False, use_drop_keys=True):
    if skip_invalid and re.search(r"Status:\s*[^,]*\bInv\b", route):
        return None  # Skip this route
    if skip_site_id:
        route = re.sub(r"Site-ID: \d+", "Site-ID: REMOVED", route)
    if skip_hostname:
        route = re.sub(r"\s*\([^)]+\)", " (HOSTNAME REMOVED", route)
    if use_drop_keys:
        for pattern, replacement in DROP_PATTERNS:
            route = pattern.sub(replacement, route)
        route = re.sub(r"\s+,", ",", route)
        route = re.sub(r",\s*,", ", ", route)
    return route.strip()

def prompt_user_file_selection(output_dir="output"):
    pre_json_files = sorted(
        glob.glob(os.path.join(output_dir, "pre_*.json")),
        key=lambda f: (os.path.basename(f).lower(), -os.path.getmtime(f)),
        reverse=True,
    )
    post_json_files = sorted(
        glob.glob(os.path.join(output_dir, "post_*.json")),
        key=lambda f: (os.path.basename(f).lower(), -os.path.getmtime(f)),
        reverse=True,
    )

    if not pre_json_files or not post_json_files:
        print(f"Need both pre_*.json and post_*.json files in {output_dir}/ for comparison.")
        exit(1)

    print("\nAvailable PRE JSON files:")
    for idx, fname in enumerate(pre_json_files, start=1):
        print(f"{idx}: {os.path.basename(fname)}")
    print("\n")

    try:
        i1 = int(input("Select the PRE file index: "))
        if not (1 <= i1 <= len(pre_json_files)):
            print("Invalid PRE selection. Index must match the PRE list.")
            exit(1)
        pre_file = pre_json_files[i1 - 1]
    except (ValueError, IndexError):
        print("Invalid PRE selection. Must be a valid index from the PRE list.")
        exit(1)

    pre_id = extract_snapshot_id(pre_file)
    matching_post_files = [f for f in post_json_files if extract_snapshot_id(f) == pre_id]
    if not matching_post_files:
        print(
            f"ERROR: No POST files match PRE identifier '{pre_id}'. "
            f"Selected PRE file: '{os.path.basename(pre_file)}'"
        )
        exit(1)

    print("\nAvailable POST JSON files (matching selected PRE):")
    for idx, fname in enumerate(matching_post_files, start=1):
        print(f"{idx}: {os.path.basename(fname)}")
    print("\n")

    try:
        i2 = int(input("Select the POST file index: "))
        if not (1 <= i2 <= len(matching_post_files)):
            print("Invalid POST selection. Index must match the POST list.")
            exit(1)
        post_file = matching_post_files[i2 - 1]
    except (ValueError, IndexError):
        print("Invalid POST selection. Must be a valid index from the POST list.")
        exit(1)

    return pre_file, post_file

def find_raw_lines_for_norm(norm_list, raw_to_norm_map):
    matches = []
    seen_norms = Counter()
    for raw, norm in raw_to_norm_map.items():
        if norm in norm_list and seen_norms[norm] < norm_list.count(norm):
            matches.append((norm, raw))
            seen_norms[norm] += 1
    return matches


def main():
    parser = argparse.ArgumentParser(description="Compare two JSON snapshots")
    parser.add_argument("-ap", "--archive-pre", action="store_true", help="Archive selected PRE file")
    parser.add_argument("-ao", "--archive-post", action="store_true", help="Archive selected POST file")
    parser.add_argument("-ss", "--skip-site-id", action="store_true", help="Ignore Site-ID in route comparison")
    parser.add_argument("-sn", "--skip-hostname", action="store_true", help="Ignore hostname in parentheses in route comparison")
    parser.add_argument("-si", "--skip-invalid", action="store_true", help="Skip routes with 'Inv' in the Status field")
    parser.add_argument("-S", "--no-skip", action="store_true", help="Do not apply DROP_KEYS during diff normalization")
    parser.add_argument(
        "--out",
        metavar="FOLDER",
        type=output_subfolder,
        help="Read snapshots and save diffs under output/FOLDER (default: output/)",
    )
    args = parser.parse_args()
    output_dir = args.out if args.out is not None else "output"
    archive_dir = os.path.join(output_dir, "archive")

    pre_files = list_json_files("pre", output_dir)
    post_files = list_json_files("post", output_dir)

    if not pre_files or not post_files:
        print(f"Could not find both pre_*.json and post_*.json in {output_dir}/")
        exit(1)

    pre_file, post_file = prompt_user_file_selection(output_dir)

    diff_name = "unknown"
    for key in ["omp_routes", "bfd_sessions", "bgp_routes", "control_connections"]:
        if key in os.path.basename(pre_file).lower():
            diff_name = key
            break

    with open(pre_file, "r") as f:
        pre_data = json.load(f)
    with open(post_file, "r") as f:
        post_data = json.load(f)

    has_diff = False
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    diff_file = os.path.join(output_dir, f"diff_{diff_name}_{now}.txt")
    diff_lines = []

    all_devices = set(pre_data.keys()) | set(post_data.keys())

    for device in sorted(all_devices):
        in_pre = device in pre_data
        in_post = device in post_data

        if in_pre and not in_post:
            has_diff = True
            block = f"\n\n\n\n\n========== {device} ==========\n\n--- Device is OFFLINE, missing in POST (AFTER) ---\n"
            print(block, end="")
            diff_lines.append(block)
            continue

        if in_post and not in_pre:
            has_diff = True
            block = f"\n\n\n\n\n========== {device} ==========\n\n--- New device is ONLINE, missing in PRE (BEFORE) ---\n"
            print(block, end="")
            diff_lines.append(block)
            continue
        
        # for each device, get all the values in list
        pre_routes_raw = pre_data.get(device, [])
        post_routes_raw = post_data.get(device, [])

        # normalized the list to dict { raw: norm, ...}
        # if no skips, raw = norm
        pre_raw_to_norm = {
            r: norm for r in pre_routes_raw
            if (
                norm := normalize_route(
                    r,
                    args.skip_site_id,
                    args.skip_hostname,
                    args.skip_invalid,
                    use_drop_keys=not args.no_skip,
                )
            ) is not None
        }
        post_raw_to_norm = {
            r: norm for r in post_routes_raw
            if (
                norm := normalize_route(
                    r,
                    args.skip_site_id,
                    args.skip_hostname,
                    args.skip_invalid,
                    use_drop_keys=not args.no_skip,
                )
            ) is not None
        }

        # count how many possible same norm in one device
        # return counter{{norm:count}, {x:y, ...}}
        # if no skips, count is always 1
        pre_norm_counter = Counter(pre_raw_to_norm.values())
        post_norm_counter = Counter(post_raw_to_norm.values())

        only_in_pre_norms = []
        only_in_post_norms = []

        # get the delta of norm in pre / post
        # if no skips, delta is alawys 0
        for norm, count in pre_norm_counter.items():
            delta = count - post_norm_counter.get(norm, 0)
            if delta > 0:
                only_in_pre_norms.extend([norm] * delta)
            #if delta > 1:
            #    print(f"PRE-DUP ---------- {norm}")            

        # get the delta of norm in post / pre
        # if no skips, delta is alawys 0
        for norm, count in post_norm_counter.items():
            delta = count - pre_norm_counter.get(norm, 0)
            if delta > 0:
                only_in_post_norms.extend([norm] * delta)
            #if delta > 1:
            #    print(f"POST-DUP ---------- {norm}") 
                
        only_in_pre_lines = find_raw_lines_for_norm(only_in_pre_norms, pre_raw_to_norm)
        only_in_post_lines = find_raw_lines_for_norm(only_in_post_norms, post_raw_to_norm)

        if only_in_pre_lines or only_in_post_lines:
            has_diff = True
            header = f"\n\n\n\n\n========== {device} ==========\n"
            print(header, end="")
            diff_lines.append(header)

            if only_in_pre_lines:
                block = f"\n--- {diff_name} in PRE but not in POST (BEFORE) ---\n"
                print(block, end="")
                diff_lines.append(block)
                for norm, raw in only_in_pre_lines:
                    if args.skip_site_id or args.skip_hostname:
                        pre_count = pre_norm_counter.get(norm, 0)
                        post_count = post_norm_counter.get(norm, 0)
                        line_with_count = f"{raw} ({pre_count}, {post_count})"
                    else:
                        line_with_count = raw
                    print(line_with_count)
                    #print(norm)
                    diff_lines.append(line_with_count + "\n")

            if only_in_post_lines:
                block = f"\n--- {diff_name} in POST but not in PRE (AFTER) ---\n"
                print(block, end="")
                diff_lines.append(block)
                for norm, raw in only_in_post_lines:
                    if args.skip_site_id or args.skip_hostname:
                        pre_count = pre_norm_counter.get(norm, 0)
                        post_count = post_norm_counter.get(norm, 0)
                        line_with_count = f"{raw} ({pre_count}, {post_count})"
                    else:
                        line_with_count = raw
                    print(line_with_count)
                    #print(norm)
                    diff_lines.append(line_with_count + "\n")

    # Strip leading newlines from the very first line
    if has_diff and diff_lines and isinstance(diff_lines[0], str):
        diff_lines[0] = diff_lines[0].lstrip("\n")
        
        with open(diff_file, "w") as out:
            out.writelines(diff_lines)
        print(f"\nComparison complete. Results saved to '{diff_file}'\n")
    else:
        if os.path.exists(diff_file):
            os.remove(diff_file)
        print("\nNo differences found. Nothing was saved.\n")

    if args.archive_pre or args.archive_post:
        os.makedirs(archive_dir, exist_ok=True)

    if args.archive_pre:
        shutil.move(pre_file, os.path.join(archive_dir, os.path.basename(pre_file)))
        print(f"Archived PRE file to {archive_dir}")
    if args.archive_post:
        shutil.move(post_file, os.path.join(archive_dir, os.path.basename(post_file)))
        print(f"Archived POST file to {archive_dir}")

if __name__ == "__main__":
    main()
