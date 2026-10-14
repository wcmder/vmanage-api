import os
import shutil
from datetime import datetime
from sdwan_api import authenticate, get_device_config
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse
from output_paths import add_output_argument


def main():
    parser = argparse.ArgumentParser(description="Fetch device running config from vManage")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)",
    )
    parser.add_argument(
        "-a",
        "--archive",
        action="store_true",
        help="Move existing runningconf files to runningconf_archive within the selected output folder",
    )
    add_output_argument(parser)
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    # Authenticate and get devices
    session, devices = authenticate(config)

    # Build base_url for API calls
    base_url = config["vmanage_host"]

    # Optional: Ask for specific system IPs
    filter_input = input("Enter comma-separated system IPs to include (leave blank for all): ").strip()
    filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",")) if filter_input else None

    # Create output folders and timestamped filenames
    output_root = args.out
    runningconf_dir = os.path.join(output_root, "runningconf")
    os.makedirs(runningconf_dir, exist_ok=True)
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    error_log = os.path.join(output_root, f"errors_runningconf_{now}.txt")

    # If -a/--archive is set, move existing files to output/runningconf_archive
    if args.archive:
        archive_dir = os.path.join(output_root, "runningconf_archive")
        os.makedirs(archive_dir, exist_ok=True)
        moved_count = 0
        for name in os.listdir(runningconf_dir):
            src = os.path.join(runningconf_dir, name)
            if os.path.isfile(src):
                dst = os.path.join(archive_dir, name)
                shutil.move(src, dst)
                moved_count += 1
        if moved_count:
            print(f"[INFO] Archived {moved_count} file(s) from {runningconf_dir} to {archive_dir}")
        else:
            print(f"[INFO] No existing files to archive in {runningconf_dir}")

    # Optional: originator system-ip → hostname mapping (kept from your example)
    originator_to_hostname = {}
    for device in devices:
        sys_ip = device.get("system-ip")
        hostname = device.get("host-name", "Unknown")
        if sys_ip:
            originator_to_hostname[sys_ip] = hostname

    errors = []
    total_devices = sum(
        1 for device in devices
        if device.get("personality", "").lower() not in ["vmanage", "vbond", "vsmart"]
        and (not filtered_sys_ips or device.get("system-ip") in filtered_sys_ips)
        and device.get("deviceId")
    )
    device_index = 0

    for device in devices:
        # Skip control-plane devices based on personality
        personality = device.get("personality", "").lower()
        if personality in ["vmanage", "vbond", "vsmart"]:
            continue  # Skip control-plane devices

        system_ip = device.get("system-ip")

        # If user gave a filter list, and this system-ip is not in it, skip
        if filtered_sys_ips and system_ip not in filtered_sys_ips:
            continue

        hostname = device.get("host-name", "unknown")
        deviceId = device.get("deviceId")

        if not deviceId:
            error_message = f"[WARN] Device {hostname} ({system_ip}) has no deviceId, skipping."
            print(error_message)
            errors.append(error_message)
            continue

        device_index += 1
        print(f"\n[INFOR] {device_index} out of {total_devices} devices ({total_devices - device_index} more)")
        print(f"[INFO] Getting running config for {hostname} ({system_ip})")

        try:
            # Use your backoff-aware helper inside get_device_config
            cfg = get_device_config(
                session=session,
                base_url=base_url,
                device=device,
                max_retries=5,
                backoff_factor=1.0,
            )

            # cfg may be JSON or plain text depending on endpoint
            if isinstance(cfg, dict):
                showrun = cfg.get("config", "")
                if not showrun:
                    # Fallback: dump entire JSON if no "config" key
                    showrun = str(cfg)
            else:
                showrun = cfg

        except Exception as e:
            error_message = f"[ERROR] Failed to fetch running config for {hostname} ({system_ip}): {e}"
            print(error_message)
            errors.append(error_message)
            continue

        # Save into output/runningconf/
        filename = os.path.join(runningconf_dir, f"{hostname}_runningconf_{now}")
        try:
            with open(filename, "w") as f:
                f.write(showrun)
            print(f"    Saved → {filename}")
        except OSError as e:
            error_message = f"[ERROR] Failed to write file for {hostname}: {e}"
            print(error_message)
            errors.append(error_message)

    # Write error log if needed
    if errors:
        try:
            with open(error_log, "w") as err_file:
                for err in errors:
                    err_file.write(err + "\n")
            print(f"\nLogged {len(errors)} errors to '{error_log}'")
        except OSError as e:
            print(f"[ERROR] Failed to write error log '{error_log}': {e}")


if __name__ == "__main__":
    main()
