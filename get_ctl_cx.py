import os
import json
from datetime import datetime
from sdwan_api import authenticate, get_ctl_cx, get_orchestrator_cx, run_loop
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse
from output_paths import add_output_argument

BLUE = "\033[34m"
GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"


def prompt_prefix():
    prefix = input("Enter prefix for the result file (e.g., pre or post): ").strip().lower()
    if prefix not in ("pre", "post"):
        print(f"⚠️  You entered '{prefix}', which is not 'pre' or 'post'.")
        confirm = input("Are you sure you want to continue with this prefix? (press Enter to continue or type a new prefix): ").strip().lower()
        if confirm:
            prefix = confirm
    return prefix


def build_originator_hostname_map(devices):
    originator_to_hostname = {}
    for device in devices:
        sys_ip = device.get("system-ip")
        hostname = device.get("host-name", "Unknown")
        if sys_ip:
            originator_to_hostname[sys_ip] = hostname
    return originator_to_hostname


def run_once(args, session, devices, config, originator_to_hostname):
    # Ask for output file prefix (e.g., pre or post)
    prefix = prompt_prefix()

    if args.controllers:
        filtered_sys_ips = None
    else:
        # Optional: Ask for specific system IPs
        filter_input = input("Enter comma-separated system IPs to include (leave blank for all): ").strip()
        filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",")) if filter_input else None

    # Create output folder and timestamped filename
    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)
    now_time = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.controllers:
        now = 'C_' + now_time
    else:
        now =  now_time    
    filename = os.path.join(output_dir, f"{prefix}_control_connections_{now}.json")
    error_log = os.path.join(output_dir, f"errors_controlx_{now}.txt")

    output_dict = {}
    errors = []
    total = 0
    
    if filtered_sys_ips:
        total = len(filtered_sys_ips)
    elif args.controllers:
        for device in devices:
            personality = device.get("personality", "").lower()
            if personality in ["vmanage", "vsmart", "vbond"]: # add back vbond
                total = total + 1
    else:
        total = len(devices)
    loop_count = 1

    for device in devices:
        
        if args.controllers:
            personality = device.get("personality", "").lower()
            if personality not in ["vmanage", "vsmart", "vbond"]: # add back vbond
                continue  # Skip control plane devices

        system_ip = device.get("system-ip")
        if filtered_sys_ips and system_ip not in filtered_sys_ips:
            continue  # Skip if not in the filter

        hostname = device.get("host-name", "Unknown")
        personality = device.get("personality", "").lower()
        is_vbond = personality == "vbond"
        connection_label = "Orchestrator Connections" if is_vbond else "Control Connections"
        print(f"\n--- Fetching {connection_label} from {hostname} ({system_ip}) ---")

        try:
            if is_vbond:
                ctl_data = get_orchestrator_cx(session, system_ip, config["vmanage_host"])
            else:
                ctl_data = get_ctl_cx(session, system_ip, config["vmanage_host"])
            print(f"{len(ctl_data)} {connection_label} found", end=" ")

            # Count session states
            up_count = 0
            down_count = 0
                    
            ctl_lines = []
            for ctl_cx in ctl_data:
                #domain_id = ctl_cx.get("domain-id", "N/A")
                #instance = ctl_cx.get("instance", "N/A")
                originator = ctl_cx.get("system-ip", "N/A")
                local_color = ctl_cx.get("local-color", "N/A")
                remote_color = ctl_cx.get("remote-color", "N/A")
                state = ctl_cx.get("state", "N/A").lower()
                site_id = ctl_cx.get("site-id", "N/A")
                protocol =  ctl_cx.get("protocol", "N/A")
                private_ip =  ctl_cx.get("private-ip", "N/A")
                public_ip =  ctl_cx.get("public-ip", "N/A")
                uptime = ctl_cx.get("uptime", "N/A")
                origin_hostname = originator_to_hostname.get(originator, "Unknown")
            
                # Count states
                if state == "up":
                    up_count += 1
                elif state == "down":
                    down_count += 1
            
                line = (
                    f"State: {state} from ({origin_hostname}), Public IP: {public_ip}, "
                    f"Private IP: {private_ip}, Remote Color: {remote_color}, "
                    f"Local Color: {local_color}, Protocol: {protocol}, Site-ID: {site_id}, "
                    f"System IP: {originator}, Uptime: {uptime}"
                )
                ctl_lines.append(line)
            
            # Print up/down counts
            print_line =  f"-> Up: {GREEN}{up_count}{RESET}, Down: {RED}{down_count}{RESET}"
            first_line =  f"-> Up: {up_count}, Down: {down_count}"
            print(print_line) 
            print(f"({BLUE}{total - loop_count}{RESET} more devices)")
            loop_count = loop_count + 1           

            if ctl_lines:
                ctl_lines.sort()
                ctl_lines.insert(0, first_line)
                output_dict[f"{hostname} ({system_ip})"] = ctl_lines

        except Exception as e:
            msg = f"\n[{hostname} ({system_ip})] Error: {str(e)}"
            print(msg.split('\n')[1])
            errors.append(msg)
            loop_count = loop_count + 1     

    # Save errors if any
    if errors:
        with open(error_log, "w") as f:
            for err in errors:
                f.write(err + "\n")
        print(f"\nLogged {len(errors)} errors to '{error_log}'")

    # Save
    if output_dict:
        with open(filename, "w") as f:
            json.dump(output_dict, f, indent=2)
        print(f"\nSaved Control Connections for {len(output_dict)} devices to '{filename}'")
    else:
        print("\nNo Control Connections collected. Nothing saved.")


def main():
    parser = argparse.ArgumentParser(description="Fetch Control Connections from vManage")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    parser.add_argument("-c", "--controllers", action="store_true", help="Only get the controllers state")
    parser.add_argument("--loop", action="store_true", help="Repeat prompts and collection without reauthenticating")
    add_output_argument(parser)
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, devices = authenticate(config)
    originator_to_hostname = build_originator_hostname_map(devices)

    def once():
        run_once(args, session, devices, config, originator_to_hostname)

    run_loop(
        once,
        args.loop,
        "\nRepeat control connection collection? (y/N): ",
    )


if __name__ == "__main__":
    main()
