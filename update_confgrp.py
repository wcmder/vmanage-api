#!/usr/bin/env python3
import argparse
import json

import sdwan_api
from conf import DEFAULT_PROJECT, PROJECT_CONFIG, confgrps


DEVICE_ID_KEYS = {"device_id", "device-id", "id"}


def _coalesce_group_list(groups_obj):
    if isinstance(groups_obj, dict):
        return groups_obj.get("items") or groups_obj.get("data") or []
    return groups_obj or []


def _group_id(group):
    return group.get("id") or group.get("configGroupId") or group.get("uuid")


def _group_name(group):
    return group.get("name") or _group_id(group) or ""


def _device_id(update):
    for key in DEVICE_ID_KEYS:
        value = update.get(key)
        if value:
            return value
    return None


def _updates_only(update):
    return {k: v for k, v in update.items() if k not in DEVICE_ID_KEYS}


def _project_confgrps(project):
    if project not in confgrps:
        valid_projects = ", ".join(sorted(confgrps)) or "none"
        raise Exception(
            f"Project '{project}' is not listed in settings.json confgrps. "
            f"Add confgrps['{project}'] or select one of: {valid_projects}"
        )

    project_groups = confgrps[project]
    if not isinstance(project_groups, dict):
        raise Exception(f"settings.json confgrps['{project}'] must be a dictionary of config-group names")
    return project_groups


def _response_json(resp, label):
    try:
        return resp.json()
    except ValueError:
        raise Exception(f"{label} returned non-JSON response. HTTP {resp.status_code}: {resp.text[:500]}")


def put_config_group_device_variables(session, vmanage_host, config_group_id, payload):
    url = f"{vmanage_host}/dataservice/v1/config-group/{config_group_id}/device/variables"
    resp = session.put(
        url,
        json=payload,
        verify=False,
        timeout=60,
        allow_redirects=False,
    )
    if resp.status_code != 200:
        raise Exception(
            f"Failed to update device variables for configuration group {config_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return _response_json(resp, "Config-group variable PUT") if resp.text.strip() else {}


def deploy_config_group_devices(session, vmanage_host, config_group_id, payload):
    url = f"{vmanage_host}/dataservice/v1/config-group/{config_group_id}/device/deploy"
    resp = session.post(
        url,
        json=payload,
        verify=False,
        timeout=60,
        allow_redirects=False,
    )
    if resp.status_code != 200:
        raise Exception(
            f"Failed to deploy configuration group {config_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return _response_json(resp, "Config-group deploy POST") if resp.text.strip() else {}


def build_put_payload(group, vars_resp, updates):
    current_by_device = {
        d.get("device-id"): d
        for d in (vars_resp.get("devices") or [])
        if d.get("device-id")
    }

    payload_devices = []
    changes = []
    errors = []

    for update in updates:
        dev_id = _device_id(update)
        requested = _updates_only(update)

        if not dev_id:
            errors.append(f"{_group_name(group)}: update is missing device_id: {update}")
            continue
        if not requested:
            errors.append(f"{_group_name(group)} {dev_id}: no variables listed to update")
            continue

        current = current_by_device.get(dev_id)
        if not current:
            errors.append(f"{_group_name(group)}: device_id not found in variables response: {dev_id}")
            continue

        var_list = current.get("variables") or []
        var_by_name = {v.get("name"): v for v in var_list if v.get("name") is not None}
        missing = sorted(set(requested) - set(var_by_name))
        if missing:
            errors.append(f"{_group_name(group)} {dev_id}: variable(s) not found: {', '.join(missing)}")
            continue

        updated_vars = []
        for var in var_list:
            name = var.get("name")
            if name in requested:
                old_value = var.get("value")
                new_value = requested[name]
                updated_vars.append({"name": name, "value": new_value})
                changes.append(
                    {
                        "group": _group_name(group),
                        "device_id": dev_id,
                        "name": name,
                        "old": old_value,
                        "new": new_value,
                    }
                )
            elif name is not None:
                updated_vars.append({"name": name, "value": var.get("value", "")})

        payload_devices.append({"device-id": dev_id, "variables": updated_vars})

    solution = group.get("solution") or vars_resp.get("family") or "sdwan"
    return {"solution": solution, "devices": payload_devices}, changes, errors


def main():
    parser = argparse.ArgumentParser(description="Update UX 2.0 config-group device variable values")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    parser.add_argument("--group", help="Only process one config-group name from settings.json")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    parser.add_argument("--dry-run", action="store_true", help="Build and print payloads without PUT")
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    try:
        project_confgrps = _project_confgrps(project)
    except Exception as e:
        print(f"[ERROR] {e}")
        return

    wanted = project_confgrps
    if args.group:
        if args.group not in project_confgrps:
            print(
                f"[ERROR] Config group '{args.group}' is not listed in "
                f"settings.json confgrps['{project}']"
            )
            return
        wanted = {args.group: project_confgrps[args.group]}

    if not wanted:
        print(f"[ERROR] No config-group variable updates found in settings.json confgrps['{project}']")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, _ = sdwan_api.authenticate(config)
    vmanage_host = config["vmanage_host"]

    groups = _coalesce_group_list(sdwan_api.get_config_groups(session, vmanage_host))
    groups_by_name = {_group_name(g): g for g in groups}

    put_jobs = []
    all_changes = []
    all_errors = []

    for name, updates in wanted.items():
        group = groups_by_name.get(name)
        if not group:
            all_errors.append(f"Config group not found: {name}")
            continue

        gid = _group_id(group)
        vars_resp = sdwan_api.get_config_group_device_variables(session, vmanage_host, gid) or {}
        payload, changes, errors = build_put_payload(group, vars_resp, updates or [])
        all_changes.extend(changes)
        all_errors.extend(errors)

        if changes:
            deploy_payload = {
                "devices": [
                    {"id": device["device-id"]}
                    for device in payload["devices"]
                ]
            }
            put_jobs.append(
                {
                    "name": name,
                    "id": gid,
                    "payload": payload,
                    "deploy_payload": deploy_payload,
                    "changes": changes,
                }
            )

    if all_errors:
        print("\n[ERROR] Validation failed:")
        for error in all_errors:
            print(f"  - {error}")
        return

    if not put_jobs:
        print("[INFO] No updates to apply.")
        return

    print("\nPlanned variable updates:")
    for change in all_changes:
        print(
            f"  - {change['group']} / {change['device_id']} / {change['name']}: "
            f"{change['old']!r} -> {change['new']!r}"
        )

    if args.dry_run:
        print("\nDry run payloads:")
        for job in put_jobs:
            print(f"\n# PUT variables: {job['name']} ({job['id']})")
            print(json.dumps(job["payload"], indent=2, sort_keys=True))
            print(f"\n# DEPLOY devices: {job['name']} ({job['id']})")
            print(json.dumps(job["deploy_payload"], indent=2, sort_keys=True))
        return

    if not args.yes:
        confirm = input("\nType 'yes' to submit the variable PUT and deploy request(s): ").strip().lower()
        if confirm != "yes":
            print("[INFO] Update cancelled.")
            return

    for job in put_jobs:
        put_config_group_device_variables(session, vmanage_host, job["id"], job["payload"])
        print(f"[INFO] Updated variables for {job['name']} ({len(job['changes'])} change(s))")
        deploy_result = deploy_config_group_devices(
            session,
            vmanage_host,
            job["id"],
            job["deploy_payload"],
        )
        task_id = deploy_result.get("parentTaskId") or deploy_result.get("id") or "n/a"
        print(
            f"[INFO] Deploy submitted for {job['name']} "
            f"({len(job['deploy_payload']['devices'])} device(s)); task={task_id}"
        )

    print("\n[INFO] Variable update and deploy complete.")


if __name__ == "__main__":
    main()
