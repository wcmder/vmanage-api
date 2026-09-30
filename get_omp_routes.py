
import os
import json
from datetime import datetime
from sdwan_api import authenticate, get_omp_routes
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse
from output_paths import add_output_argument

BLUE = "\033[34m"
RESET = "\033[0m"

def main():
    parser = argparse.ArgumentParser(description="Fetch OMP routes from vManage")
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

    # Ask for output file prefix (e.g., pre or post)
    prefix = input("Enter prefix for the result file (e.g., pre or post): ").strip().lower()
    
    if prefix not in ("pre", "post"):
        print(f"⚠️  You entered '{prefix}', which is not 'pre' or 'post'.")
        confirm = input("Are you sure you want to continue with this prefix? (press Enter to continue or type a new prefix): ").strip().lower()
        if confirm:
            prefix = confirm

    # Optional: Ask for specific system IPs
    filter_input = input("Enter comma-separated system IPs to include (leave blank for all): ").strip()
    filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",")) if filter_input else None

    # Create output folder and timestamped filename
    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)
    now = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = os.path.join(output_dir, f"{prefix}_omp_routes_{now}.json")
    error_log = os.path.join(output_dir, f"errors_omp_{now}.txt")

    # Build originator system-ip → hostname mapping
    originator_to_hostname = {}
    for device in devices:
        sys_ip = device.get("system-ip")
        hostname = device.get("host-name", "Unknown")
        if sys_ip:
            originator_to_hostname[sys_ip] = hostname

    output_dict = {}
    errors = []

    if filtered_sys_ips:
        total = len(filtered_sys_ips)
    else:
        total = len(devices)
    loop_count = 1

    for device in devices:
        personality = device.get("personality", "").lower()
        if personality in ["vmanage", "vbond", "vsmart"]:
            if not filtered_sys_ips:
                loop_count = loop_count + 1  
            print('SKIP controller')
            continue  # Skip control plane devices

        system_ip = device.get("system-ip")
        if filtered_sys_ips and system_ip not in filtered_sys_ips:
            continue  # Skip if not in the filter

        local_hostname = device.get("host-name", "Unknown")
        print(f"\n--- Fetching OMP routes from {local_hostname} ({system_ip}) ---")
        try:
            routes = get_omp_routes(session, system_ip, config["vmanage_host"])
            #print(f"temp check {len(routes)}")
            print(f"OMP Routes Received at {local_hostname} ({system_ip})")

            device_routes = []

            for route in routes:
                status = route.get("status", "N/A")
                
                #if not all(flag in status for flag in ["C", "I", "R"]):
                #    continue  # Only include routes with C, I, and R

                vpn_id = route.get("vpn-id", "N/A")
                prefix = route.get("prefix", "N/A")
                color = route.get("color", "N/A")
                encap =  route.get("encap", "N/A")
                protocol =  route.get("protocol", "N/A")
                site_id = str(route.get("site-id", "N/A"))
                originator = route.get("originator", "N/A")
                origin_hostname = originator_to_hostname.get(originator, "Unknown")
                #vdevice_host_name = route.get("vdevice-host-name", "N/A")

                line = f"VPN: {vpn_id}, Prefix: {prefix}, Status: {status}, Color: {color}, Encap: {encap}, Protocol: {protocol}, From: Site-ID: {site_id} ({origin_hostname})"
                #print(line)
                device_routes.append(line)

            if device_routes:
                key = f"{local_hostname} ({system_ip})"
                output_dict[key] = device_routes
                print(f"Total route count: {BLUE}{len(device_routes)}{RESET}")
            
            print(f"({BLUE}{total - loop_count}{RESET} more devices)")
            loop_count = loop_count + 1

        except Exception as e:
            error_message = f"\n[{local_hostname} ({system_ip})] Error: {str(e)}"
            print(error_message.split('\n')[1])
            errors.append(error_message)
            loop_count = loop_count + 1
            
    # save error to file
    if errors:
        with open(error_log, "w") as err_file:
            for err in errors:
                err_file.write(err + "\n")
        print(f"\nLogged {len(errors)} errors to '{error_log}'")    

    # Save results to JSON file only if not empty
    if output_dict:
        with open(filename, "w") as f:
            json.dump(output_dict, f, indent=2)
        print(f"\n Saved {len(output_dict)} device route sets to '{filename}'")
    else:
        print("\n No matching system-ip found. Nothing was saved.")
        
if __name__ == "__main__":
    main()
