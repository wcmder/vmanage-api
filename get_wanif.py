import os
import csv
import argparse
from output_paths import add_output_argument
from datetime import datetime

from sdwan_api import authenticate, api_get_with_backoff, prompt_for_system_ip_filter
from conf import DEFAULT_PROJECT, PROJECT_CONFIG

RED = "\033[31m"
RESET = "\033[0m"


WANIF_ENDPOINT = "/dataservice/device/control/waninterface"

CSV_FIELDS = [
    "vdevice-host-name",
    "vdevice-name",
    "interface",
    "color",
    "carrier",
    "admin-state",
    "operation-state",
    "private-ip",
    "public-ip",
    "private-port",
    "public-port",
    "nat-type",
    "restrict-str",
    "control-str",
    "preference",
    "weight",
    "low-bandwidth-link",
    "last-resort",
    "vbond-as-stun-server",
    "wan-port-hopped",
    "wan-time-since-port-hop",
    "last-conn-time",
    "last-conn-time-date",
    "spi-change",
    "num-vsmarts",
    "num-vmanages",
    "per-wan-max-controllers",
    "instance",
    "index",
    "private-ipv6",
    "vmanage-connection-preference",
    "vdevice-dataKey",
    "lastupdated",
]

CSV_HEADER_MAP = {
    "spi-change": "SPI REKEY",
}


def format_timestamp(value):
    if value in (None, "", "N/A"):
        return "N/A"

    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value)


def fetch_wanif_data(session, vmanage_host, system_ip):
    url = f"{vmanage_host.rstrip('/')}{WANIF_ENDPOINT}?deviceId={system_ip}"
    resp = api_get_with_backoff(session, url, timeout=90)

    if not resp:
        raise Exception(f"Failed to fetch WAN interface data for {system_ip}.")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch WAN interface data for {system_ip}: "
            f"{resp.status_code}\n{resp.text}"
        )

    try:
        payload = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON received for WAN interface data from {system_ip}.")

    if "data" not in payload:
        raise Exception(f"Missing 'data' field in WAN interface response from {system_ip}.")

    records = payload.get("data", [])
    for record in records:
        record["lastupdated"] = format_timestamp(record.get("lastupdated"))
        record["last-conn-time-date"] = format_timestamp(record.get("last-conn-time-date"))
        record.setdefault("vdevice-name", system_ip)

    return records


def print_sample(records):
    print(f"WAN interface records: {len(records)}")
    if not records:
        return

    header = (
        f"{'Hostname':25} {'Device IP':15} {'Interface':24} {'Color':20} "
        f"{'Oper':8} {'SPI REKEY':18}"
    )
    print(header)
    print("-" * len(header))

    for record in records[:20]:
        print(
            f"{record.get('vdevice-host-name', 'N/A'):25} "
            f"{record.get('vdevice-name', 'N/A'):15} "
            f"{record.get('interface', 'N/A'):24} "
            f"{record.get('color', 'N/A'):20} "
            f"{record.get('operation-state', 'N/A'):8} "
            f"{record.get('spi-change', 'N/A'):15} "
        )

    if len(records) > 20:
        print(f"... showing first 20 of {len(records)} records")


def save_csv(records, output_dir="output"):
    os.makedirs(output_dir, exist_ok=True)

    now = datetime.now().strftime("%Y%m%d_%H%M")
    filename = os.path.join(output_dir, f"wanif_{now}.csv")

    with open(filename, "w", newline="") as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow([CSV_HEADER_MAP.get(field, field) for field in CSV_FIELDS])

        for record in records:
            writer.writerow([record.get(field, "N/A") for field in CSV_FIELDS])

    print(f"[INFO] CSV saved: {filename}")


def main():
    parser = argparse.ArgumentParser(description="Fetch WAN interfaces from vManage")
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

    wanif_data = []
    selected_devices = []
    errors = []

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
        print(f"[INFO] Fetching WAN interface data from {hostname} ({system_ip}) [{index}/{total}]...")

        try:
            records = fetch_wanif_data(session, config["vmanage_host"], system_ip)
            wanif_data.extend(records)
            print(f"  waninterface: {len(records)} record(s)")
        except Exception as exc:
            msg = f"[{hostname} ({system_ip})] Error: {exc}"
            print(f"  {RED}{msg}{RESET}")
            errors.append(msg)

        print()

    wanif_data.sort(
        key=lambda record: (
            record.get("vdevice-host-name", ""),
            record.get("vdevice-name", ""),
            record.get("interface", ""),
            record.get("color", ""),
        )
    )

    print_sample(wanif_data)
    print()
    save_csv(wanif_data, output_dir=args.out)

    if errors:
        print(f"[WARN] Encountered {len(errors)} fetch error(s).")


if __name__ == "__main__":
    main()
