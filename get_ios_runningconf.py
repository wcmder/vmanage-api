
import os
from datetime import datetime
from sdwan_api import authenticate,  get_ios_conf
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse
from output_paths import add_output_argument

def main():
    parser = argparse.ArgumentParser(description="Fetch Device runinng config from vManage")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    add_output_argument(parser)
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, devices = authenticate(config)

    # Optional: Ask for specific system IPs
    filter_input = input("Enter comma-separated system IPs to include (leave blank for all): ").strip()
    filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",")) if filter_input else None

    # Create output folder and timestamped filename
    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    error_log = os.path.join(output_dir, f"errors_runningconf_{now}.txt")

    # Build originator system-ip → hostname mapping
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
        and device.get("uuid")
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
        uuid = device.get("uuid")

        if not uuid:
            error_message =  f"[WARN] Device {hostname} ({system_ip}) has no UUID, skipping."
            print(error_message)
            errors.append(error_message)
            continue

        device_index += 1
        print(f"\n[INFOR] {device_index} out of {total_devices} devices ({total_devices - device_index} more)")
        print(f"[INFO] Getting show run for {hostname} ({system_ip}, {uuid})")

        try:
            showrun = get_ios_conf(session, uuid, config["vmanage_host"])
        except Exception as e:
            error_message = f"[ERROR] {e}"
            print(error_message)
            errors.append(error_message)
            continue

        filename = os.path.join(output_dir, f"{hostname}_runningconf_{now}")
        try:
            with open(filename, "w") as f:
                f.write(showrun)
            print(f"    Saved → {filename}")
        except OSError as e:
            error_message = f"[ERROR] Failed to write file for {hostname}: {e}"
            print(error_message)
            errors.append(error_message)
            # save error to file
            
    if errors:
        with open(error_log, "w") as err_file:
            for err in errors:
                err_file.write(err + "\n")
        print(f"\nLogged {len(errors)} errors to '{error_log}'")        
        
if __name__ == "__main__":
    main()
