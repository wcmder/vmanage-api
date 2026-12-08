#!/usr/bin/env python3
import argparse
import copy
import json

import sdwan_api
from conf import DEFAULT_PROJECT, PROJECT_CONFIG, plygrps


DEVICE_ID_KEYS = {"device_id", "device-id", "id"}
SELECTOR_KEYS = {
    "profile_type",
    "profile-type",
    "profile",
    "parcel_type",
    "parcel-type",
    "policy_type",
    "policy-type",
    "policy",
    "policy_name",
    "policy-name",
    "parcel_id",
    "parcel-id",
    "sequence_id",
    "sequence-id",
    "new_sequence_id",
    "new-sequence-id",
}
GROUP_SELECTOR_KEYS = {
    "profile_type",
    "profile-type",
    "profile",
    "parcel_type",
    "parcel-type",
    "policy_type",
    "policy-type",
    "policy",
    "policy_name",
    "policy-name",
    "parcel_id",
    "parcel-id",
}

SUPPORTED_POLICIES = {
    "application-priority": {
        "parcels_from_profile": True,
        "parcel_paths": {
            "traffic-policy": "traffic-policy",
            "qos-policy": "qos-policy",
        },
    },
    "dns-security": {
        "parcels_from_profile": False,
        "parcel_paths": {
            "dns": "dns",
        },
    },
    "embedded-security": {
        "parcels_from_profile": False,
        "parcel_paths": {
            "policy": "policy",
            "unified/ngfirewall": "unified/ngfirewall",
            "ngfirewall": "unified/ngfirewall",
        },
    },
    "sig-security": {
        "parcels_from_profile": False,
        "parcel_paths": {
            "sig": "sig",
        },
    },
}


def _coalesce_group_list(groups_obj):
    if isinstance(groups_obj, dict):
        return groups_obj.get("items") or groups_obj.get("data") or []
    return groups_obj or []


def _group_id(group):
    return group.get("id") or group.get("policyGroupId") or group.get("uuid")


def _group_name(group):
    return group.get("name") or _group_id(group) or ""


def _profile_id(profile):
    return profile.get("id") or profile.get("profileId")


def _profile_type(profile):
    return profile.get("type") or profile.get("profileType")


def _device_id(update):
    for key in DEVICE_ID_KEYS:
        value = update.get(key)
        if value:
            return value
    return None


def _updates_only(update):
    return {
        k: _normalize_update_value(k, v)
        for k, v in update.items()
        if k not in DEVICE_ID_KEYS and k not in SELECTOR_KEYS
    }


def _normalize_update_value(key, value):
    if key == "diaInterface" and isinstance(value, str):
        return [value]
    return value


def _selector_value(update, *keys):
    for key in keys:
        if key in update and update[key] is not None:
            return update[key]
    return None


def _normalize_parcel_type(value):
    aliases = {
        "ngfirewall": "unified/ngfirewall",
        "ngfw": "unified/ngfirewall",
        "qos": "qos-policy",
        "traffic": "traffic-policy",
        "dns-security": "dns",
        "sig-security": "sig",
    }
    return aliases.get(value, value)


def _project_plygrps(project):
    if project not in plygrps:
        valid_projects = ", ".join(sorted(plygrps)) or "none"
        raise Exception(
            f"Project '{project}' is not listed in settings.json plygrps. "
            f"Add plygrps['{project}'] or select one of: {valid_projects}"
        )

    project_groups = plygrps[project]
    if not isinstance(project_groups, dict):
        raise Exception(f"settings.json plygrps['{project}'] must be a dictionary of policy-group names")
    return project_groups


def _group_updates(group_name, group_config):
    if isinstance(group_config, list):
        return group_config
    if not isinstance(group_config, dict):
        raise Exception(f"{group_name}: policy-group configuration must be a list or dictionary")

    unexpected_keys = sorted(
        set(group_config) - GROUP_SELECTOR_KEYS - DEVICE_ID_KEYS - {"updates"}
    )
    if unexpected_keys:
        raise Exception(
            f"{group_name}: unsupported group-level key(s): {', '.join(unexpected_keys)}"
        )

    updates = group_config.get("updates")
    if not isinstance(updates, list):
        raise Exception(f"{group_name}: dictionary configuration must include an updates list")

    defaults = {
        key: value
        for key, value in group_config.items()
        if key in GROUP_SELECTOR_KEYS or key in DEVICE_ID_KEYS
    }
    merged_updates = []
    for operation_number, update in enumerate(updates, start=1):
        if not isinstance(update, dict):
            raise Exception(f"{group_name}: update {operation_number} must be a dictionary")
        merged = dict(defaults)
        merged.update(update)
        merged_updates.append(merged)
    return merged_updates


def _supported_profiles(group, profile_type_filter=None):
    profiles = []
    for profile in group.get("profiles") or []:
        profile_type = _profile_type(profile)
        if profile_type not in SUPPORTED_POLICIES or not _profile_id(profile):
            continue
        if profile_type_filter and profile_type != profile_type_filter:
            continue
        profiles.append(profile)
    return profiles


def _coalesce_parcel_list(parcels_obj):
    if isinstance(parcels_obj, dict):
        return parcels_obj.get("associatedProfileParcels") or parcels_obj.get("data") or parcels_obj.get("items") or []
    return parcels_obj or []


def _profile_parcels(session, vmanage_host, profile):
    profile_id = _profile_id(profile)
    profile_type = _profile_type(profile)
    spec = SUPPORTED_POLICIES[profile_type]

    if spec["parcels_from_profile"]:
        profile_data = sdwan_api.get_application_priority_profile(session, vmanage_host, profile_id)
        parcels = _coalesce_parcel_list(profile_data)
    else:
        parcels = []
        seen_paths = []
        for parcel_path in spec["parcel_paths"].values():
            if parcel_path in seen_paths:
                continue
            seen_paths.append(parcel_path)
            parcels_resp = sdwan_api.get_sdwan_feature_profile_parcels(
                session,
                vmanage_host,
                profile_type,
                profile_id,
                parcel_path,
            )
            parcels.extend(_coalesce_parcel_list(parcels_resp))

    parcels = [
        parcel
        for parcel in parcels
        if parcel.get("parcelId") and parcel.get("parcelType") in spec["parcel_paths"]
    ]

    hydrated_parcels = []
    for parcel in parcels:
        if _parcel_name(parcel):
            hydrated_parcels.append(parcel)
            continue

        parcel_type = parcel["parcelType"]
        parcel_id = parcel["parcelId"]
        detail = sdwan_api.get_sdwan_feature_profile_parcel(
            session,
            vmanage_host,
            profile_type,
            profile_id,
            _parcel_path(profile_type, parcel_type),
            parcel_id,
        )
        hydrated = copy.deepcopy(parcel)
        if isinstance(detail, dict):
            if "payload" in detail:
                hydrated.update(detail)
            elif "data" in detail:
                hydrated.update({key: value for key, value in detail.items() if key != "data"})
                hydrated["payload"] = copy.deepcopy(detail)
            else:
                hydrated.update(detail)
        hydrated.setdefault("parcelId", parcel_id)
        hydrated.setdefault("parcelType", parcel_type)
        hydrated_parcels.append(hydrated)

    return hydrated_parcels


def _parcel_path(profile_type, parcel_type):
    return SUPPORTED_POLICIES[profile_type]["parcel_paths"][parcel_type]


def _parcel_name(parcel):
    payload = parcel.get("payload")
    return parcel.get("name") or parcel.get("parcelName") or (
        payload.get("name") if isinstance(payload, dict) else None
    )


def _parcel_put_payload(parcel):
    payload = {}
    parcel_name = _parcel_name(parcel)
    if not parcel_name:
        raise Exception(
            f"{parcel.get('parcelType')} parcel {parcel.get('parcelId')} does not include the required name"
        )
    payload["name"] = parcel_name

    nested_payload = parcel.get("payload") if isinstance(parcel.get("payload"), dict) else {}
    description = parcel.get("description")
    if description is None:
        description = nested_payload.get("description")
    if description is not None:
        payload["description"] = description

    if isinstance(parcel.get("payload"), dict) and "data" in parcel["payload"]:
        payload["data"] = copy.deepcopy(parcel["payload"]["data"])
    elif "data" in parcel:
        payload["data"] = copy.deepcopy(parcel["data"])
    else:
        raise Exception(f"{parcel.get('parcelType')} parcel {parcel.get('parcelId')} does not include payload.data")

    return payload


def _set_field_value(obj, field_name, new_value, changes, path=""):
    count = 0
    if isinstance(obj, dict):
        for key, value in obj.items():
            item_path = f"{path}.{key}" if path else key
            if key == field_name:
                if isinstance(value, dict) and "value" in value:
                    old_value = value.get("value")
                    value["value"] = new_value
                else:
                    old_value = value
                    obj[key] = new_value
                changes.append({"path": item_path, "old": old_value, "new": new_value})
                count += 1
            else:
                count += _set_field_value(value, field_name, new_value, changes, item_path)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            count += _set_field_value(item, field_name, new_value, changes, f"{path}[{idx}]")
    return count


def _wrapped_value(value):
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


def _sequence_id(sequence):
    return _wrapped_value(sequence.get("sequenceId"))


def _sequence_id_matches(actual, wanted):
    return actual == wanted or str(actual) == str(wanted)


def _find_sequences(obj, wanted_sequence_id, path=""):
    matches = []
    if isinstance(obj, dict):
        if "sequenceId" in obj and _sequence_id_matches(_sequence_id(obj), wanted_sequence_id):
            matches.append((obj, path))
        else:
            for key, value in obj.items():
                item_path = f"{path}.{key}" if path else key
                matches.extend(_find_sequences(value, wanted_sequence_id, item_path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            matches.extend(_find_sequences(item, wanted_sequence_id, f"{path}[{idx}]"))
    return matches


def _set_sequence_id(sequence, new_sequence_id, changes, path):
    current = sequence["sequenceId"]
    old_value = _wrapped_value(current)
    if isinstance(current, dict) and "value" in current:
        current["value"] = new_sequence_id
    else:
        sequence["sequenceId"] = new_sequence_id
    item_path = f"{path}.sequenceId" if path else "sequenceId"
    changes.append({"path": item_path, "old": old_value, "new": new_sequence_id})


def _parse_requested_updates(group_name, updates):
    device_ids = []
    deploy_all = False
    operations = []
    errors = []

    for operation_number, update in enumerate(updates, start=1):
        dev_id = _device_id(update)
        values = _updates_only(update)
        profile_type = _selector_value(update, "profile_type", "profile-type", "profile")
        parcel_type = _selector_value(update, "parcel_type", "parcel-type", "policy_type", "policy-type")
        parcel_type = _normalize_parcel_type(parcel_type) if parcel_type else None
        policy_name = _selector_value(update, "policy_name", "policy-name", "policy")
        parcel_id = _selector_value(update, "parcel_id", "parcel-id")
        sequence_id = _selector_value(update, "sequence_id", "sequence-id")
        requested_sequence_id = _selector_value(update, "new_sequence_id", "new-sequence-id")
        scope_label = dev_id or "all associated devices"

        if not dev_id:
            deploy_all = True
        if not values and requested_sequence_id is None:
            errors.append(f"{group_name} {scope_label}: no key/value changes listed")
            continue
        if requested_sequence_id is not None and sequence_id is None:
            errors.append(f"{group_name} {scope_label}: new-sequence-id requires sequence-id")
            continue

        if profile_type and profile_type not in SUPPORTED_POLICIES:
            errors.append(f"{group_name}: unsupported profile type: {profile_type}")
            continue
        if parcel_type:
            all_parcel_types = {
                item
                for spec in SUPPORTED_POLICIES.values()
                for item in spec["parcel_paths"]
            }
            if parcel_type not in all_parcel_types:
                errors.append(f"{group_name}: unsupported parcel type: {parcel_type}")
                continue

        if dev_id:
            device_ids.append(dev_id)
        operations.append(
            {
                "number": operation_number,
                "selectors": {
                    "profile_type": profile_type,
                    "parcel_type": parcel_type,
                    "policy_name": policy_name,
                    "parcel_id": parcel_id,
                    "sequence_id": sequence_id,
                },
                "requested": values,
                "new_sequence_id": requested_sequence_id,
                "parcel_hits": 0,
                "sequence_hits": 0,
                "key_hits": {key: 0 for key in values},
            }
        )

    return list(dict.fromkeys(device_ids)), deploy_all, operations, errors


def _operation_matches_parcel(operation, profile_type, parcel_type, parcel_name, parcel_id):
    selectors = operation["selectors"]
    return (
        (selectors["profile_type"] is None or selectors["profile_type"] == profile_type)
        and (selectors["parcel_type"] is None or selectors["parcel_type"] == parcel_type)
        and (selectors["policy_name"] is None or selectors["policy_name"] == parcel_name)
        and (selectors["parcel_id"] is None or selectors["parcel_id"] == parcel_id)
    )


def build_jobs(session, vmanage_host, wanted):
    groups = _coalesce_group_list(sdwan_api.get_policy_groups(session, vmanage_host, solution="sdwan"))
    groups_by_name = {_group_name(g): g for g in groups}

    jobs = []
    all_changes = []
    all_errors = []

    for name, group_config in wanted.items():
        group = groups_by_name.get(name)
        if not group:
            all_errors.append(f"Policy group not found: {name}")
            continue

        try:
            updates = _group_updates(name, group_config)
        except Exception as e:
            all_errors.append(str(e))
            continue

        gid = _group_id(group)
        device_ids, deploy_all, operations, errors = _parse_requested_updates(name, updates or [])
        all_errors.extend(errors)
        if errors:
            continue

        members = sdwan_api.get_policy_group_devices(session, vmanage_host, gid)
        associated_ids = list(
            dict.fromkeys(
                member.get("id") or member.get("device-id") or member.get("deviceId")
                for member in members
                if member.get("id") or member.get("device-id") or member.get("deviceId")
            )
        )
        missing_devices = sorted(set(device_ids) - set(associated_ids))
        if missing_devices:
            all_errors.append(f"{name}: device_id not associated to policy group: {', '.join(missing_devices)}")
            continue
        deploy_device_ids = associated_ids if deploy_all else device_ids
        if not deploy_device_ids:
            all_errors.append(f"{name}: policy group has no associated devices to deploy")
            continue

        profiles = [
            profile
            for profile in _supported_profiles(group)
            if any(
                operation["selectors"]["profile_type"] is None
                or operation["selectors"]["profile_type"] == _profile_type(profile)
                for operation in operations
            )
        ]
        if not profiles:
            all_errors.append(f"{name}: no supported policy profile found")
            continue

        parcel_jobs = []
        profile_errors = []
        for profile in profiles:
            profile_id = _profile_id(profile)
            profile_type = _profile_type(profile)
            try:
                parcels = _profile_parcels(session, vmanage_host, profile)
            except Exception as e:
                profile_errors.append(f"{name}: failed to fetch {profile_type} parcels: {e}")
                continue

            for parcel in parcels:
                parcel_type = parcel.get("parcelType")
                parcel_name = _parcel_name(parcel)
                parcel_id = parcel.get("parcelId")
                parcel_operations = [
                    operation
                    for operation in operations
                    if _operation_matches_parcel(
                        operation, profile_type, parcel_type, parcel_name, parcel_id
                    )
                ]
                if not parcel_operations:
                    continue
                for operation in parcel_operations:
                    operation["parcel_hits"] += 1

                payload = _parcel_put_payload(parcel)
                parcel_changes = []
                operation_roots = []
                for operation in parcel_operations:
                    sequence_id = operation["selectors"]["sequence_id"]
                    roots = [(payload["data"], "data")]
                    if sequence_id is not None:
                        roots = _find_sequences(payload["data"], sequence_id, "data")
                        operation["sequence_hits"] += len(roots)
                    operation_roots.append((operation, roots))

                # Resolve every sequence against the original payload before applying
                # changes. This allows safe swaps such as 10 -> 20 and 20 -> 10.
                for operation, update_roots in operation_roots:
                    for update_root, update_path in update_roots:
                        for key, value in operation["requested"].items():
                            changed = _set_field_value(update_root, key, value, parcel_changes, update_path)
                            operation["key_hits"][key] += changed
                        if operation["new_sequence_id"] is not None:
                            _set_sequence_id(
                                update_root,
                                operation["new_sequence_id"],
                                parcel_changes,
                                update_path,
                            )

                if parcel_changes:
                    parcel_jobs.append(
                        {
                            "profile_type": profile_type,
                            "profile_id": profile_id,
                            "parcel_type": parcel_type,
                            "parcel_path": _parcel_path(profile_type, parcel_type),
                            "parcel_id": parcel_id,
                            "payload": payload,
                            "changes": parcel_changes,
                        }
                    )
                    for change in parcel_changes:
                        all_changes.append(
                            {
                                "group": name,
                                "profile_type": profile_type,
                                "parcel_type": parcel_type,
                                "parcel_id": parcel_id,
                                **change,
                            }
                        )

        all_errors.extend(profile_errors)

        for operation in operations:
            selectors = operation["selectors"]
            sequence_id = selectors["sequence_id"]
            if selectors["policy_name"] is not None and not operation["parcel_hits"]:
                all_errors.append(
                    f"{name}: operation {operation['number']} policy-name not found: "
                    f"{selectors['policy_name']}"
                )
                continue
            if sequence_id is not None and not operation["sequence_hits"]:
                all_errors.append(
                    f"{name}: operation {operation['number']} sequence-id not found: {sequence_id}"
                )
                continue
            for key, count in operation["key_hits"].items():
                if not count:
                    selector_desc = ", ".join(
                        f"{key}={value}" for key, value in selectors.items() if value is not None
                    ) or "supported policy parcels"
                    all_errors.append(
                        f"{name}: operation {operation['number']} key not found in {selector_desc}: {key}"
                    )

        if parcel_jobs:
            jobs.append(
                {
                    "name": name,
                    "id": gid,
                    "parcel_jobs": parcel_jobs,
                    "deploy_payload": {"devices": [{"id": dev_id} for dev_id in deploy_device_ids]},
                }
            )

    return jobs, all_changes, all_errors


def main():
    parser = argparse.ArgumentParser(description="Update UX 2.0 policy-group policy parcel values")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    parser.add_argument("--group", help="Only process one policy-group name from settings.json")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    parser.add_argument("--dry-run", action="store_true", help="Build and print payloads without PUT/deploy")
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    try:
        project_plygrps = _project_plygrps(project)
    except Exception as e:
        print(f"[ERROR] {e}")
        return

    wanted = project_plygrps
    if args.group:
        if args.group not in project_plygrps:
            print(
                f"[ERROR] Policy group '{args.group}' is not listed in "
                f"settings.json plygrps['{project}']"
            )
            return
        wanted = {args.group: project_plygrps[args.group]}

    if not wanted:
        print(f"[ERROR] No policy-group updates found in settings.json plygrps['{project}']")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, _ = sdwan_api.authenticate(config)
    vmanage_host = config["vmanage_host"]

    jobs, changes, errors = build_jobs(session, vmanage_host, wanted)
    if errors:
        print("\n[ERROR] Validation failed:")
        for error in errors:
            print(f"  - {error}")
        return

    if not jobs:
        print("[INFO] No updates to apply.")
        return

    print("\nPlanned policy updates:")
    for change in changes:
        print(
            f"  - {change['group']} / {change['profile_type']} / "
            f"{change['parcel_type']} / {change['parcel_id']} / {change['path']}: "
            f"{change['old']!r} -> {change['new']!r}"
        )

    if args.dry_run:
        print("\nDry run payloads:")
        for job in jobs:
            for parcel_job in job["parcel_jobs"]:
                print(
                    f"\n# PUT {parcel_job['profile_type']} {parcel_job['parcel_type']}: "
                    f"{job['name']} ({parcel_job['parcel_id']})"
                )
                print(json.dumps(parcel_job["payload"], indent=2, sort_keys=True))
            print(f"\n# DEPLOY policy group: {job['name']} ({job['id']})")
            print(json.dumps(job["deploy_payload"], indent=2, sort_keys=True))
        return

    if not args.yes:
        confirm = input("\nType 'yes' to submit the policy parcel PUT and deploy request(s): ").strip().lower()
        if confirm != "yes":
            print("[INFO] Update cancelled.")
            return

    for job in jobs:
        for parcel_job in job["parcel_jobs"]:
            sdwan_api.put_sdwan_feature_profile_parcel(
                session,
                vmanage_host,
                parcel_job["profile_type"],
                parcel_job["profile_id"],
                parcel_job["parcel_path"],
                parcel_job["parcel_id"],
                parcel_job["payload"],
            )
            print(
                f"[INFO] Updated {parcel_job['profile_type']} {parcel_job['parcel_type']} "
                f"{parcel_job['parcel_id']} "
                f"for {job['name']} ({len(parcel_job['changes'])} change(s))"
            )

        deploy_result = sdwan_api.deploy_policy_group_devices(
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

    print("\n[INFO] Policy update and deploy complete.")


if __name__ == "__main__":
    main()
