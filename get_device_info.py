import os
import csv
import argparse
from output_paths import add_output_argument
from datetime import datetime
from urllib.parse import quote

from sdwan_api import (
    authenticate,
    api_get_with_backoff,
    prompt_for_system_ip_filter,
)
from conf import DEFAULT_PROJECT, PROJECT_CONFIG


HARDWARE_SYSTEM_FIELDS = {"rommon-version"}
CONTROLLER_TYPES = {"vmanage", "vsmart", "vbond"}


# =====================================================================
#  REAL-TIME HARDWARE SYSTEM INFORMATION
# =====================================================================
def get_hardware_system_info(session, vmanage_host, system_ip):
    """Retrieve the first /device/hardware/system record for a device."""
    device_id = quote(str(system_ip), safe="")
    url = (
        f"{vmanage_host.rstrip('/')}/dataservice/device/hardware/system"
        f"?deviceId={device_id}"
    )
    resp = api_get_with_backoff(session, url)

    if resp is None:
        print(f"[WARN] No hardware-system response for {system_ip}.")
        return {}
    if resp.status_code != 200:
        print(
            f"[WARN] Failed to fetch system info for {system_ip}: "
            f"HTTP {resp.status_code}"
        )
        return {}

    try:
        payload = resp.json()
    except ValueError:
        print(f"[WARN] Invalid hardware-system JSON for {system_ip}.")
        return {}

    data = payload.get("data", []) if isinstance(payload, dict) else []
    return data[0] if data and isinstance(data[0], dict) else {}


# =====================================================================
#  DEVICE FIELD PICKER (board-serial now, expandable later)
# =====================================================================
def get_device_field(project):
    """
    Retrieve the device list and allow the user to select one or more
    fields detected under /dataservice/device (including uuid).
    The returned records use a generic key "fields".
    """

    # ----------------------------------------------------------
    # 1. Validate & load config
    # ----------------------------------------------------------
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'.")
        return None, []

    config = PROJECT_CONFIG[project]
    vmanage_host = config["vmanage_host"]

    # ----------------------------------------------------------
    # 2. Authenticate → get full device list
    # ----------------------------------------------------------
    session, devices = authenticate(config)
    if not devices:
        print("[ERROR] No devices returned from vManage.")
        return None, []

    print(f"\n[INFO] Retrieved {len(devices)} devices from vManage\n")

    filtered_system_ips = prompt_for_system_ip_filter(devices)
    if filtered_system_ips:
        devices = [
            device
            for device in devices
            if device.get("system-ip", device.get("deviceId"))
            in filtered_system_ips
        ]
        if not devices:
            print("[ERROR] None of the requested system IPs were found.")
            return None, []
        print(f"[INFO] Selected {len(devices)} matching device(s).\n")

    # ----------------------------------------------------------
    # 3. Detect selectable fields
    # ----------------------------------------------------------
    candidate_keys = {
        "board-serial",
        "serialNumber",
        "chassisNumber",
        "chasisNumber",
        "uuid",
        "version",
    } | HARDWARE_SYSTEM_FIELDS

    detected_fields = set()
    for d in devices:
        for key in d:
            if key in candidate_keys:
                detected_fields.add(key)

    # These fields come from /device/hardware/system, not /device.
    detected_fields.update(HARDWARE_SYSTEM_FIELDS)

    detected_fields = sorted(detected_fields)

    # Ensure board-serial always appears first
    if "board-serial" not in detected_fields:
        detected_fields.insert(0, "board-serial")

    # ----------------------------------------------------------
    # 4. User menu
    # ----------------------------------------------------------
    print("Fields already included: host-name, system-ip, device-model")
    print("Select additional field(s) to export:")
    print("-------------------------------------")
    for idx, field in enumerate(detected_fields, 1):
        print(f"{idx} - {field}")

    choice = input("Enter your choice(s), e.g. 1,3: ").strip()

    try:
        selected_indices = []
        for item in choice.split(","):
            item = item.strip()
            if not item:
                continue

            selected_index = int(item) - 1
            if selected_index < 0 or selected_index >= len(detected_fields):
                raise ValueError

            if selected_index not in selected_indices:
                selected_indices.append(selected_index)

        if not selected_indices:
            raise ValueError
    except Exception:
        print("[WARN] Invalid selection. Defaulting to board-serial.")
        selected_indices = [detected_fields.index("board-serial")]

    selected_fields = [detected_fields[idx] for idx in selected_indices]

    print(f"\nUsing field(s): {', '.join(selected_fields)}\n")

    # ----------------------------------------------------------
    # 5. Build normalized data
    # ----------------------------------------------------------
    results = []
    fetch_hardware_system = bool(HARDWARE_SYSTEM_FIELDS & set(selected_fields))
    if fetch_hardware_system:
        print(
            f"Fetching hardware system data: 0/{len(devices)} devices",
            end="",
            flush=True,
        )

    for device_number, d in enumerate(devices, 1):
        realtime_fields = {}
        if fetch_hardware_system:
            device_roles = (
                str(d.get("device-type", "")).lower(),
                str(d.get("personality", "")).lower(),
            )
            is_controller = any(
                controller_type in role
                for role in device_roles
                for controller_type in CONTROLLER_TYPES
            )

            if is_controller:
                realtime_fields = {
                    field: "N/A" for field in HARDWARE_SYSTEM_FIELDS
                }
            else:
                realtime_fields = {
                    field: "offline" for field in HARDWARE_SYSTEM_FIELDS
                }
                system_ip = d.get("system-ip", d.get("deviceId"))
                if system_ip:
                    fetched_fields = get_hardware_system_info(
                        session, vmanage_host, system_ip
                    )
                    if fetched_fields:
                        realtime_fields = fetched_fields
            print(
                f"\rFetching hardware system data: "
                f"{device_number}/{len(devices)} devices",
                end="",
                flush=True,
            )

        out = {
            "hostname": d.get("host-name", "N/A"),
            "system_ip": d.get("system-ip", d.get("deviceId", "N/A")),
            "model": d.get("device-model", d.get("deviceModel", "N/A")),
            "fields": {
                field: (
                    realtime_fields.get(field, "N/A")
                    if field in HARDWARE_SYSTEM_FIELDS
                    else d.get(field, "N/A")
                )
                for field in selected_fields
            },
            "field_names": selected_fields,
        }

        if "uuid" in selected_fields:
            uuid_val = out["fields"].get("uuid", "N/A")

            # vEdge: real UUID → DO NOT extract
            if len(uuid_val) == 36 and uuid_val.count("-") == 4:
                out["serial_from_uuid"] = "N/A (vEdge UUID)"

            # IOS-XE SD-WAN: model-serial format
            elif "-" in uuid_val:
                out["serial_from_uuid"] = uuid_val.split("-")[-1]

            else:
                out["serial_from_uuid"] = "N/A"

        results.append(out)

    if fetch_hardware_system:
        print()

    return selected_fields, results


# =====================================================================
#  MAIN — prints and saves CSV
# =====================================================================
def main():
    parser = argparse.ArgumentParser(description="Fetch /device fields from vManage")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)"
    )
    add_output_argument(parser, default_folder="reports")
    args = parser.parse_args()

    project = args.project.lower().strip()

    selected_fields, device_info = get_device_field(project)
    if not device_info:
        return

    # ----------------------------------------------------------
    # SORT device_info by the first selected field
    # ----------------------------------------------------------
    primary_field = selected_fields[0]
    device_info.sort(
        key=lambda d: (
            d["fields"].get(primary_field, "")
            if d["fields"].get(primary_field) not in (None, "N/A")
            else ""
        )
    )
    if not device_info:
        return

    # ----------------------------------------------------------
    # DISPLAY
    # ----------------------------------------------------------
    extra_col = "serial_from_uuid" if "uuid" in selected_fields else None

    header_line = f"{'Hostname':40} {'System-IP':15} {'Model':20}"
    for field in selected_fields:
        header_line += f" {field:30}"
    if extra_col:
        header_line += f" {extra_col:20}"

    print("\n" + header_line)
    print("-" * 140)

    for d in device_info:
        line = f"{d['hostname']:40} {d['system_ip']:15} {d['model']:20}"
        for field in selected_fields:
            line += f" {d['fields'].get(field, 'N/A'):30}"
        if extra_col:
            line += f" {d[extra_col]:20}"
        print(line)

    # ----------------------------------------------------------
    # SAVE CSV
    # ----------------------------------------------------------
    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)

    now = datetime.now().strftime("%Y%m%d_%H%M")
    filename = os.path.join(output_dir, f"device_info_report_{now}.csv")

    with open(filename, "w", newline="") as csvfile:
        writer = csv.writer(csvfile)

        # CSV header
        header = ["Hostname", "System-IP", "Model"] + selected_fields
        if extra_col:
            header.append(extra_col)
        writer.writerow(header)

        # CSV rows
        for d in device_info:
            row = [d["hostname"], d["system_ip"], d["model"]]
            for field in selected_fields:
                row.append(d["fields"].get(field, "N/A"))
            if extra_col:
                row.append(d["serial_from_uuid"])
            writer.writerow(row)

    print(f"\n[INFO] CSV saved: {filename}\n")


# =====================================================================
# ENTRY POINT
# =====================================================================
if __name__ == "__main__":
    main()
