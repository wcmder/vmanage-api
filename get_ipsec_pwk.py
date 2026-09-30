import os
import csv
import argparse
from output_paths import add_output_argument
from datetime import datetime

from sdwan_api import authenticate, api_get_with_backoff, prompt_for_system_ip_filter
from conf import DEFAULT_PROJECT, PROJECT_CONFIG


PWK_ENDPOINTS = {
    "pwk-inbound": "/dataservice/device/ipsec/pwk/inbound",
    "pwk-outbound": "/dataservice/device/ipsec/pwk/outbound",
    "inbound": "/dataservice/device/ipsec/inbound",
    "outbound": "/dataservice/device/ipsec/outbound",
}

CSV_FIELDS = [
    "vdevice-host-name",
    #"vdevice-name",
    "source-ip",
    "source-port",
    "dest-ip",
    "dest-port",
    "local-tloc-address",
    "local-tloc-color",
    #"local-tloc-index",
    "remote-tloc-address",
    "remote-tloc-color",
    #"remote-tloc-index",
    "sa-index",
    "tunnel-mtu",
    "negotiated-encryption-algo",
    #"pwk-spi",
    #"pkey-id",
    #"is-ah-auth",
    #"pkey-hash",
    #"nonce-hash",
    #"ss-hash",
    #"d-key-hash",
    #"vdevice-dataKey",
    #"lastupdated",
]


def format_tloc_with_hostname(ip_address, hostname_map):
    hostname = hostname_map.get(ip_address)
    if hostname:
        return f"{ip_address} ({hostname})"
    return ip_address or "N/A"


def format_timestamp(value):
    if value in (None, "", "N/A"):
        return "N/A"

    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value)

def fetch_pwk_data(session, vmanage_host, endpoint_name, system_ip):
    url = (
        f"{vmanage_host.rstrip('/')}{PWK_ENDPOINTS[endpoint_name]}"
        f"?deviceId={system_ip}"
    )
    resp = api_get_with_backoff(session, url, timeout=90)

    if not resp:
        raise Exception(f"Failed to fetch {endpoint_name} data.")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch {endpoint_name} data for {system_ip}: "
            f"{resp.status_code}\n{resp.text}"
        )

    try:
        payload = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON received for {endpoint_name} data from {system_ip}.")

    if "data" not in payload:
        raise Exception(f"Missing 'data' field in {endpoint_name} response from {system_ip}.")

    records = payload.get("data", [])
    for record in records:
        record["lastupdated"] = format_timestamp(record.get("lastupdated"))
        record.setdefault("vdevice-name", system_ip)

    return records


def prompt_export_selection():
    options = {
        "1": "pwk-inbound",
        "2": "pwk-outbound",
        "3": "inbound",
        "4": "outbound",
    }

    print("\nSelect IPSec dataset(s) to export:")
    print("----------------------------------")
    print("1 - pwk-inbound")
    print("2 - pwk-outbound")
    print("3 - inbound")
    print("4 - outbound")

    choice = input("Enter your choice(s), e.g. 1 or 1,3,4: ").strip()

    try:
        selected = []
        for item in choice.split(","):
            item = item.strip()
            if not item:
                continue

            direction = options[item]
            if direction not in selected:
                selected.append(direction)

        if not selected:
            raise ValueError
    except Exception:
        print("[WARN] Invalid selection. Defaulting to pwk-inbound.")
        selected = ["pwk-inbound"]

    print(f"\nUsing dataset(s): {', '.join(selected)}\n")
    return selected


def print_sample(endpoint_name, records):
    print(f"{endpoint_name.upper()} records: {len(records)}")
    if not records:
        return

    header = (
        f"{'Hostname':25} {'Source IP':15} {'Dest IP':15} "
        f"{'Local TLOC':18} {'Remote TLOC':40} {'Last Updated':19}"
    )
    print(header)
    print("-" * len(header))

    for record in records[:20]:
        print(
            f"{record.get('vdevice-host-name', 'N/A'):25} "
            f"{record.get('source-ip', 'N/A'):15} "
            f"{record.get('dest-ip', 'N/A'):15} "
            f"{record.get('local-tloc-address', 'N/A'):18} "
            f"{record.get('remote-tloc-display', record.get('remote-tloc-address', 'N/A')):40} "
            f"{record.get('lastupdated', 'N/A'):19}"
        )

    if len(records) > 20:
        print(f"... showing first 20 of {len(records)} records")


def save_csv(endpoint_name, records, output_dir="output"):
    os.makedirs(output_dir, exist_ok=True)

    now = datetime.now().strftime("%Y%m%d_%H%M")
    filename = os.path.join(output_dir, f"ipsec_{endpoint_name}_{now}.csv")

    with open(filename, "w", newline="") as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(CSV_FIELDS)

        for record in records:
            row = []
            for field in CSV_FIELDS:
                if field == "remote-tloc-address":
                    row.append(
                        record.get("remote-tloc-display", record.get(field, "N/A"))
                    )
                else:
                    row.append(record.get(field, "N/A"))
            writer.writerow(row)

    print(f"[INFO] CSV saved: {filename}")


def main():
    parser = argparse.ArgumentParser(description="Fetch IPSec PWK data from vManage")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)"
    )
    add_output_argument(parser)
    args = parser.parse_args()

    project = args.project.lower().strip()

    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'.")
        return

    config = PROJECT_CONFIG[project]

    session, devices = authenticate(config)
    filtered_sys_ips = prompt_for_system_ip_filter(devices)
    system_ip_to_hostname = {
        device.get("system-ip"): device.get("host-name", "N/A")
        for device in devices
        if device.get("system-ip")
    }

    ipsec_data = {name: [] for name in PWK_ENDPOINTS}

    selected_devices = []
    for device in devices:
        personality = device.get("personality", "").lower()
        if personality in ["vmanage", "vbond", "vsmart"]:
            continue

        system_ip = device.get("system-ip")
        if not system_ip:
            continue

        if filtered_sys_ips and system_ip not in filtered_sys_ips:
            continue

        selected_devices.append(device)

    if not selected_devices:
        print("[WARN] No matching WAN edge devices found.")
        return

    total = len(selected_devices)
    for index, device in enumerate(selected_devices, 1):
        hostname = device.get("host-name", "N/A")
        system_ip = device.get("system-ip", "N/A")
        print(f"[INFO] Fetching IPSec data from {hostname} ({system_ip}) [{index}/{total}]...")

        for endpoint_name in PWK_ENDPOINTS:
            records = fetch_pwk_data(session, config["vmanage_host"], endpoint_name, system_ip)
            for record in records:
                remote_tloc = record.get("remote-tloc-address")
                record["remote-tloc-display"] = format_tloc_with_hostname(
                    remote_tloc, system_ip_to_hostname
                )
            ipsec_data[endpoint_name].extend(records)
            print(f"  {endpoint_name}: {len(records)} record(s)")

        print()

    for endpoint_name in PWK_ENDPOINTS:
        ipsec_data[endpoint_name].sort(
            key=lambda record: (
                record.get("vdevice-host-name", ""),
                record.get("vdevice-name", ""),
                record.get("source-ip", ""),
                record.get("dest-ip", ""),
            )
        )

    for endpoint_name in PWK_ENDPOINTS:
        print_sample(endpoint_name, ipsec_data[endpoint_name])
        print()

    selected_directions = prompt_export_selection()
    for endpoint_name in selected_directions:
        save_csv(endpoint_name, ipsec_data[endpoint_name], output_dir=args.out)


if __name__ == "__main__":
    main()
