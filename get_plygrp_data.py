#!/usr/bin/env python3
import argparse
import datetime
import json
import os
import pathlib
import time

import sdwan_api
from conf import DEFAULT_PROJECT, PROJECT_CONFIG


def _coalesce_group_list(groups_obj):
    if isinstance(groups_obj, dict):
        return groups_obj.get("items") or groups_obj.get("data") or []
    return groups_obj or []


def _group_id(group):
    return group.get("id") or group.get("policyGroupId") or group.get("uuid")


def _group_name(group):
    return group.get("name") or _group_id(group) or ""


def _device_id(device):
    return device.get("id") or device.get("device-id") or device.get("deviceId")


def _profile_id(profile):
    return profile.get("id") or profile.get("profileId")


def _profile_name(profile):
    return profile.get("name") or profile.get("profileName") or _profile_id(profile) or ""


def _profile_type(profile):
    return profile.get("type") or profile.get("profileType")


def format_time(value):
    if value in (None, "", "N/A"):
        return value
    try:
        return datetime.datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return value


def format_saved_timestamps(value):
    timestamp_fields = {"createdOn", "lastUpdatedOn"}
    if isinstance(value, dict):
        return {
            key: format_time(item) if key in timestamp_fields else format_saved_timestamps(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [format_saved_timestamps(item) for item in value]
    return value


def safe_filename_part(value):
    return "".join(
        char if char.isalnum() or char in ("-", "_", ".") else "_"
        for char in str(value)
    ).strip("_") or "unknown"


def policy_group_without_policy_object_profiles(group):
    output = dict(group)
    output["profiles"] = [
        profile
        for profile in (group.get("profiles") or [])
        if _profile_type(profile) != "policy-object"
    ]
    return output


def get_profile_values(session, vmanage_host, profiles):
    values = []
    for profile in profiles or []:
        profile_type = _profile_type(profile)
        profile_id = _profile_id(profile)
        if profile_type == "policy-object":
            continue

        entry = {
            "id": profile_id,
            "name": _profile_name(profile),
            "type": profile_type,
            "values": {},
            "errors": {},
        }

        if profile_type == "application-priority" and profile_id:
            try:
                profile_data = sdwan_api.get_application_priority_profile(
                    session,
                    vmanage_host,
                    profile_id,
                )
                entry["values"]["profile"] = profile_data
            except Exception as e:
                entry["errors"]["profile"] = str(e)

        values.append(entry)

    return values


def export_policy_groups(session, vmanage_host, outdir, name_filter=None, solution="sdwan", sleep=0.05):
    outdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    groups = sdwan_api.get_policy_groups(session, vmanage_host, solution=solution)
    groups = _coalesce_group_list(groups)
    groups.sort(key=lambda g: (_group_name(g), _group_id(g) or ""))

    selected_groups = []
    for group in groups:
        gid = _group_id(group)
        name = _group_name(group)
        if not gid:
            continue
        if name_filter and name_filter not in name:
            continue
        selected_groups.append(group)

    max_name_len = max((len(safe_filename_part(_group_name(g))) for g in selected_groups), default=0)
    written = 0
    skipped = 0
    errors = []

    for group in selected_groups:
        gid = _group_id(group)
        name = _group_name(group)
        safe_name = safe_filename_part(name)
        out = outdir / f"{safe_name}_{ts}.json"

        try:
            members = sdwan_api.get_policy_group_devices(session, vmanage_host, gid)
            device_ids = [device_id for device_id in (_device_id(member) for member in members) if device_id]
            if not device_ids:
                print(f"SKIP : {safe_name.ljust(max_name_len)} (0 devices)")
                skipped += 1
                continue

            variables = sdwan_api.get_policy_group_device_variables(
                session,
                vmanage_host,
                gid,
                device_ids=device_ids,
            )
            variables_schema = sdwan_api.get_policy_group_device_variables_schema(
                session,
                vmanage_host,
                gid,
            )
            payload = {
                "policy_group": policy_group_without_policy_object_profiles(group),
                "profile_values": get_profile_values(
                    session,
                    vmanage_host,
                    group.get("profiles") or [],
                ),
                "device_associations": members,
                "device_variables_schema": variables_schema,
                "device_variables": variables,
            }

            with out.open("w", encoding="utf-8") as f:
                json.dump(format_saved_timestamps(payload), f, indent=2)

            devices = variables.get("devices") if isinstance(variables, dict) else []
            device_count = len(devices or device_ids)
            print(f"SAVED: {safe_name.ljust(max_name_len)} ({device_count} devices)")
            written += 1
        except Exception as e:
            error_text = str(e)
            if "PLGRP0014" in error_text or "no device associated to policy group" in error_text.lower():
                print(f"SKIP : {safe_name.ljust(max_name_len)} (0 devices)")
                skipped += 1
                continue
            msg = f"{name} ({gid}): {e}"
            errors.append(msg)
            print(f"ERROR: {msg}")

        time.sleep(sleep)

    return {
        "written": written,
        "skipped": skipped,
        "errors": errors,
        "totalg": len(groups),
        "selected": len(selected_groups),
    }


def archive_existing_json(outdir):
    if not outdir.exists():
        return

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    archive_dir = pathlib.Path("output") / "policy_groups_json_archive" / ts
    archive_dir.mkdir(parents=True, exist_ok=True)
    for f in outdir.glob("*.json"):
        target = archive_dir / f.name
        f.replace(target)
        print(f"Archived: {f.name} -> {archive_dir}")


def build_project_config(args):
    proj = PROJECT_CONFIG.get(args.project)
    if not proj:
        raise SystemExit(
            f"Unknown project: {args.project}. "
            f"Available: {', '.join(PROJECT_CONFIG.keys())}"
        )
    return proj


def main():
    parser = argparse.ArgumentParser(description="Export JSONs for UX 2.0 Policy Groups")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT)
    parser.add_argument("--name-contains")
    parser.add_argument("--solution", default="sdwan", help="Policy group solution filter (default: sdwan)")
    parser.add_argument(
        "--outdir",
        type=pathlib.Path,
        default=pathlib.Path("output") / "policy_groups_json",
    )
    parser.add_argument("-a", "--archive", action="store_true")
    args = parser.parse_args()

    cfg = build_project_config(args)
    session, _ = sdwan_api.authenticate(cfg)
    session.verify = False
    print()

    if args.archive:
        archive_existing_json(args.outdir)

    result = export_policy_groups(
        session=session,
        vmanage_host=cfg["vmanage_host"],
        outdir=args.outdir,
        name_filter=args.name_contains,
        solution=args.solution,
    )

    print(
        f"\nSummary: {result['written']} JSON saved, "
        f"{result['skipped']} empty policy groups skipped, "
        f"{len(result['errors'])} errors, "
        f"{result['selected']} selected policy groups, "
        f"{result['totalg']} total policy groups"
    )
    print(f"\nDONE! see folder -> {args.outdir}\n")


if __name__ == "__main__":
    main()
