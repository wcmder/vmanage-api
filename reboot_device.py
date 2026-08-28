import argparse

from conf import DEFAULT_PROJECT, PROJECT_CONFIG
from sdwan_api import authenticate, reboot_devices


def main():
    parser = argparse.ArgumentParser(description="Reboot Cisco SD-WAN devices from vManage")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)",
    )
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, devices = authenticate(config)

    filter_input = input(
        "Enter comma-separated system IPs to reboot (required): "
    ).strip()
    filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",") if ip.strip())

    if not filtered_sys_ips:
        print("[ERROR] Reboot requires explicit system IP selection. No devices selected.")
        return

    selected_devices = []
    skipped = []

    for device in devices:
        system_ip = device.get("system-ip")
        if system_ip not in filtered_sys_ips:
            continue

        personality = (device.get("personality") or "").lower()
        if personality in ["vmanage", "vbond", "vsmart"]:
            skipped.append(
                f"{device.get('host-name', 'Unknown')} ({system_ip}) personality={personality}"
            )
            continue

        selected_devices.append(device)

    found_ips = {device.get("system-ip") for device in selected_devices}
    missing_ips = sorted(filtered_sys_ips - found_ips)

    if skipped:
        print("\n[WARN] Skipping non-edge devices:")
        for item in skipped:
            print(f"  - {item}")

    if missing_ips:
        print("\n[WARN] These system IP(s) were not found as eligible edge devices:")
        for ip in missing_ips:
            print(f"  - {ip}")

    if not selected_devices:
        print("\n[ERROR] No eligible edge devices selected for reboot.")
        return

    print("\nDevices selected for reboot:")
    for device in selected_devices:
        print(
            f"  - {device.get('host-name', 'Unknown')} "
            f"({device.get('system-ip', 'N/A')}) "
            f"personality={device.get('personality', 'N/A')} "
            f"deviceIP={device.get('system-ip', 'N/A')} "
            f"deviceId={device.get('uuid', device.get('deviceId', 'N/A'))}"
        )

    confirm = input("\nType 'yes' to submit the reboot request: ").strip().lower()
    if confirm != "yes":
        print("[INFO] Reboot cancelled.")
        return

    try:
        task_id = reboot_devices(session, selected_devices, config["vmanage_host"])
    except Exception as exc:
        print(f"[ERROR] {exc}")
        return

    print(f"\n[INFO] Reboot request submitted successfully.")
    print(f"[INFO] Task ID: {task_id}")
    print("[INFO] You can check task progress with get_tasks.py")


if __name__ == "__main__":
    main()
