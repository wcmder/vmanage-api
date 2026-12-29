#!/usr/bin/env python3
import os
import csv
import argparse
import pathlib
import time
import datetime
from collections import Counter

import sdwan_api
from conf import DEFAULT_PROJECT, PROJECT_CONFIG


def _coalesce_group_list(groups_obj):
    if isinstance(groups_obj, dict):
        return groups_obj.get("items") or groups_obj.get("data") or []
    return groups_obj or []


def _is_missing_value(value):
    return value is None or value == ""


def _schema_variable_names(schema):
    """Read variable lists or JSON Schema properties, preserving declaration order."""
    names = []
    seen = set()

    def add(name):
        if isinstance(name, str) and name and name not in seen:
            names.append(name)
            seen.add(name)

    def visit(node):
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict) and "name" in item:
                    add(item["name"])
                else:
                    visit(item)
        elif isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                # Each key is a variable; its nested properties describe its
                # value, label and metadata, rather than additional variables.
                for name in properties:
                    add(name)
                return
            for key, value in node.items():
                if key != "properties" and isinstance(value, (dict, list)):
                    visit(value)

    visit(schema)
    return names


def export_all_groups(session, vmanage_host, outdir, name_filter=None, sleep=0.05, template=False):
    """
    Inventory-free export for vManage 20.15+ UX 2.0:
      - Membership: /v1/config-group/{id}/device/associate
      - Variables : /v1/config-group/{id}/device/variables

    Template mode:
      - Write CSV with HEADERS ONLY
      - Do NOT skip empty groups
      - Headers come from group variable schemas, including sub-features
      - Do not fetch device associations or values
    """
    outdir.mkdir(parents=True, exist_ok=True)
    error_file = outdir / "error.txt"
    # Start a fresh error log for this export run.
    error_file.write_text("", encoding="utf-8")
    ts = datetime.datetime.now().strftime("%Y%m%d")

    # 1) Fetch & sort groups
    groups = sdwan_api.get_config_groups(session, vmanage_host)
    groups = _coalesce_group_list(groups)
    groups.sort(key=lambda g: (g.get("name") or g.get("id") or g.get("configGroupId") or g.get("uuid") or ""))

    # 2) Prefetch membership & prep alignment
    members_by_gid = {}
    names_for_alignment = []
    max_devices = 0

    for g in groups:
        gid = g.get("id") or g.get("configGroupId") or g.get("uuid")
        name = g.get("name") or gid or ""
        if not gid:
            continue
        if name_filter and name_filter not in name:
            continue

        members = [] if template else sdwan_api.get_config_group_devices(session, vmanage_host, gid)
        members_by_gid[gid] = {"name": name, "members": members}

        safe_name = name.replace(os.sep, "_")
        names_for_alignment.append(safe_name)
        max_devices = max(max_devices, len(members or []))

    maxlen = max((len(n) for n in names_for_alignment), default=0)
    count_width = max(1, len(str(max_devices)))

    HEADER_MAP = {
        "system_ip": "System IP",
        "host_name": "Host Name",
        "site_id": "Site Id",
        "ipv6_strict_control": "Dual Stack IPv6 Default",
        "pseudo_commit_timer": "Rollback Timer (sec)",
    }

    written = skipped = total_devices = failed = 0

    # 3) Export per group
    for g in groups:
        gid = g.get("id") or g.get("configGroupId") or g.get("uuid")
        name = g.get("name") or gid or ""
        if not gid:
            continue
        if name_filter and name_filter not in name:
            continue

        cache = members_by_gid.get(gid, {})
        members = cache.get("members") or []
        safe_name = name.replace(os.sep, "_")

        # Non-template mode: keep original skip behavior
        if not members and not template:
            print(f"SKIP : {safe_name.ljust(maxlen)} ({'0'.rjust(count_width)} devices)")
            skipped += 1
            continue

        ordered_var_names = []
        dev_vars = {}
        seen = set()

        if template:
            try:
                schema = sdwan_api.get_config_group_device_variables_schema(session, vmanage_host, gid)
            except Exception as exc:
                with error_file.open("a", encoding="utf-8") as f:
                    f.write(f"ERROR: {name} ({gid}): {exc}\n")
                print(f"     : {safe_name.ljust(maxlen)} (failed - see error file)")
                failed += 1
                time.sleep(sleep)
                continue
            ordered_var_names = _schema_variable_names(schema)
            if not ordered_var_names:
                print(
                    f"ERROR: No variable headers recognized for {name}. "
                    "The group may have no variables or use an unsupported schema format."
                )
                failed += 1
                continue
        elif members:
            vars_resp = sdwan_api.get_config_group_device_variables(session, vmanage_host, gid) or {}

            for d in (vars_resp.get("devices") or []):
                dev_key = d.get("device-id")
                if not dev_key:
                    continue

                vmap = {}
                for v in (d.get("variables") or []):
                    nm = v.get("name")
                    if nm is None:
                        continue
                    val = v.get("value")
                    if isinstance(val, list):
                        val = ", ".join(str(item) for item in val)
                    vmap[nm] = val
                    if nm not in seen:
                        ordered_var_names.append(nm)
                        seen.add(nm)

                dev_vars[dev_key] = vmap

        col7_var = ordered_var_names[5] if len(ordered_var_names) >= 6 else None
        col8_var = ordered_var_names[6] if len(ordered_var_names) >= 7 else None

        # Group VPN columns at the first VPN position and sort them alphabetically.
        vpn_names = sorted(v for v in ordered_var_names if v.startswith("vpn"))
        if vpn_names:
            first_vpn = next(i for i, v in enumerate(ordered_var_names) if v.startswith("vpn"))
            ordered_var_names = (
                ordered_var_names[:first_vpn]
                + vpn_names
                + [v for v in ordered_var_names[first_vpn:] if not v.startswith("vpn")]
            )

        # Build headers and rows from the same order to keep values aligned.
        cols = ["Device ID"] + [HEADER_MAP.get(v, v) for v in ordered_var_names]

        good = True

        out = outdir / f"{safe_name}_{ts}.csv"
        duplicates = [header for header, count in Counter(cols).items() if count > 1]
        if duplicates:
            print(f"ERROR: {out}: duplicate headers: {', '.join(repr(h) for h in duplicates)}")
            failed += 1
            continue

        with out.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(cols)

            if not template:
                for m in members:
                    dev_id = m.get("id", "")
                    vmap = dev_vars.get(dev_id) or {}

                    if col7_var and _is_missing_value(vmap.get(col7_var)):
                        good = False
                    if col8_var and _is_missing_value(vmap.get(col8_var)):
                        good = False

                    row = [dev_id] + [vmap.get(v, "") for v in ordered_var_names]
                    w.writerow(row)

        total_devices += len(members)
        cnt = str(len(members)).rjust(count_width)
        status = "TEMPLATE" if template else ("good" if good else "BAD")

        detail = f"{len(ordered_var_names)} variables / TEMPLATE" if template else f"{cnt} devices / {status}"
        print(f"SAVED: {safe_name.ljust(maxlen)} ({detail})")
        written += 1
        time.sleep(sleep)

    return {
        "written": written,
        "skipped": skipped,
        "failed": failed,
        "totalg": len(groups),
        "totald": total_devices,
    }


def build_project_config(args):
    proj = PROJECT_CONFIG.get(args.project)
    if not proj:
        raise SystemExit(
            f"Unknown project: {args.project}. "
            f"Available: {', '.join(PROJECT_CONFIG.keys())}"
        )
    return proj


def main():
    ap = argparse.ArgumentParser(description="Export CSVs for UX 2.0 Configuration Groups (20.15+)")
    ap.add_argument("-p", "--project", default=DEFAULT_PROJECT)
    ap.add_argument("--name-contains")
    output_args = ap.add_mutually_exclusive_group()
    output_args.add_argument("--outdir", type=pathlib.Path,
                    default=pathlib.Path("output") / "config_groups_csv")
    output_args.add_argument("--out", type=pathlib.Path, metavar="DIR",
                             help="Save to output/DIR (created automatically)")
    ap.add_argument("-a", "--archive", action="store_true")
    ap.add_argument("-t", "--template", action="store_true",
                    help="Export group variable schema headers, including empty groups; ignore device values")
    args = ap.parse_args()

    if args.out is not None:
        if args.out.is_absolute() or ".." in args.out.parts or not args.out.parts:
            ap.error("--out must be a relative directory under output, without '..'")
        args.outdir = pathlib.Path("output") / args.out

    cfg = build_project_config(args)
    session, _ = sdwan_api.authenticate(cfg)
    session.verify = False

    if args.archive and args.outdir.exists():
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        archive_dir = pathlib.Path("output") / "config_groups_csv_archive" / ts
        archive_dir.mkdir(parents=True, exist_ok=True)
        for f in args.outdir.glob("*.csv"):
            target = archive_dir / f.name
            f.replace(target)
            print(f"Archived: {f.name} -> {archive_dir}")

    res = export_all_groups(
        session=session,
        vmanage_host=cfg["vmanage_host"],
        outdir=args.outdir,
        name_filter=args.name_contains,
        template=args.template,
    )

    print(
        f"\nSummary: {res['written']} CSV saved, "
        f"{res['skipped']} empty group skipped, "
        f"{res['failed']} failed, "
        f"{res['totalg']} config groups, "
        + ("device data not queried" if args.template else f"{res['totald']} devices")
    )
    print(f"\nDONE! see folder -> {args.outdir}\n")


if __name__ == "__main__":
    main()
