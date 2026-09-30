import os
import json
import csv
import time
from datetime import datetime
from sdwan_api import authenticate, api_get_with_backoff
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse
from output_paths import add_output_argument


def main(interface):
    parser = argparse.ArgumentParser(description="Fetch interface IPs from vManage")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)",
    )
    add_output_argument(parser)
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(
            f"[ERROR] Unknown project '{project}'. "
            f"Valid options: {', '.join(PROJECT_CONFIG.keys())}"
        )
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, devices = authenticate(config)

    # print and save
    print(f"\n{'Count':10} {'Hostname':80} {'System IP':15} {interface + ' IP':15}")
    print("-" * 120)

    output_rows = []
    error_rows = []

    count = 1   
    for device in devices:
        found = False
        ip_address = ""
        hostname = device.get("host-name", "N/A")
        system_ip = device.get("system-ip", "N/A")
        vmanage_host = config["vmanage_host"]
        intf_url = f"{vmanage_host}/dataservice/device/interface?deviceId={system_ip}"

        intf_resp = api_get_with_backoff(session, intf_url)

        if not intf_resp:
            error_msg = f"Failed to fetch interface for {hostname} ({system_ip})"
            print(error_msg)
            count = count + 1
            error_rows.append(error_msg)
            output_rows.append([error_msg, "", ""])
            # Go to next device
            time.sleep(0.1)
            continue

        # GigabitEthernet0/0/0 or Loopback1
        for eif in intf_resp.json().get("data", []):
            if eif.get("ifname") == interface:
                ip_address = eif.get("ip-address", "N/A")
                newformat = f'{{"hostname": "{hostname}", "ip": "{ip_address}"}},'
                print(f"{count:<10} {newformat:80} {system_ip:15} {ip_address:15}")
                output_rows.append([newformat, hostname, system_ip, ip_address])
                found = True
                count = count + 1
                break

        if not found:
            print(f"{count:<10} {hostname:80} {system_ip:15} {ip_address:15}")
            count = count + 1
            output_rows.append([hostname, "", system_ip, ip_address])

        # Small pause to avoid hammering vManage and hitting HTTP 429
        time.sleep(0.1)

    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)
    now = datetime.now().strftime("%Y%m%d_%H%M")
    fname = interface.replace("/", "")
    filename = os.path.join(output_dir, f"{fname}_ip_json_report_{now}.csv")

    with open(filename, "w", newline="") as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(["(json)", "Hostname", "System IP", f"{interface} IP"])
        output_rows.sort(key=lambda x: x[2], reverse=True)
        writer.writerows(output_rows)

    # Write error log if we saw any failures
    if error_rows:
        error_filename = os.path.join(output_dir, f"{fname}_ip_errors_{now}.log")
        with open(error_filename, "w") as errfile:
            for line in error_rows:
                errfile.write(line + "\n")
        print(f"[INFO] Wrote error details to {error_filename}")


if __name__ == "__main__":
    # Define available interfaces
    interfaces = {
        "1": "Loopback1",
        "2": "GigabitEthernet0/0/0",
    }

    # Display options dynamically
    print("Select an interface by number:")
    for key, value in interfaces.items():
        print(f"{key} - {value}")

    # Get user input
    choice = input("Enter your choice: ")

    # Lookup and handle invalid input
    interface = interfaces.get(choice)
    if not interface:
        print("Invalid choice.")
    else:
        main(interface)
