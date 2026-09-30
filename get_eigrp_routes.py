import os
import json
from datetime import datetime
from sdwan_api import authenticate, get_eigrp_routes
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse
from output_paths import add_output_argument

BLUE = "\033[34m"
RESET = "\033[0m"

def main():
    parser = argparse.ArgumentParser(description="Fetch eigrp routes from vManage")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    add_output_argument(parser)
    args = parser.parse_args()

    printed_debug = False

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, devices = authenticate(config)

    # Ask for output file origin (e.g., pre or post)
    origin = input("Enter origin for the result file (e.g., pre or post): ").strip().lower()

    if origin not in ("pre", "post"):
        print(f"⚠️  You entered '{origin}', which is not 'pre' or 'post'.")
        confirm = input("Are you sure you want to continue with this origin? (press Enter to continue or type a new origin): ").strip().lower()
        if confirm:
            origin = confirm

    # Optional: Ask for specific system IPs
    filter_input = input("Enter comma-separated system IPs to include (leave blank for all): ").strip()
    filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",")) if filter_input else None

    # Create output folder and timestamped filename
    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)
    now = datetime.now().strftime("%Y%m%d_%H%M%S")

    filename = os.path.join(output_dir, f"{origin}_eigrp_routes_{now}.json")
    error_log = os.path.join(output_dir, f"errors_eigrp_{now}.txt")

    # Build system-ip → hostname mapping
    sysip_to_hostname = {}
    for device in devices:
        sys_ip = device.get("system-ip")
        hostname = device.get("host-name", "Unknown")
        if sys_ip:
            sysip_to_hostname[sys_ip] = hostname

    output_dict = {}
    errors = []

    if filtered_sys_ips:
        total = len(filtered_sys_ips)
        #print(total)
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
        print(f"\n--- Fetching eigrp routes from {local_hostname} ({system_ip}) ---")
        try:
            routes = get_eigrp_routes(session, system_ip, config["vmanage_host"])
            print(f"eigrp Routes Received at {local_hostname} ({system_ip})")

            # ======================================================
            # DEBUG: Print ALL available interface fields once
            # ======================================================
            if routes and printed_debug:
                print("\n[DEBUG] Available keys in eigrp record:\n")

                # Print all keys sorted
                keys = sorted(routes[0].keys())
                for k in keys:
                    print(f"  {k}")

                print("\n[DEBUG] Sample values for each key:\n")
                for k in keys:
                    print(f"  {k:25} = {routes[0].get(k)}")

                print("\n[DEBUG] End of eigrp field dump\n")

                printed_debug = False

            device_routes = []

            for route in routes:
                afi = route.get("afi", "N/A")
                origin = route.get("origin", "N/A")
                infosource = route.get("infosource", "")
                omptag = route.get("omp-tag", "")
                nexthop = route.get("nexthop", "N/A")

                line = f"Origin: {origin}, AFI: {afi}, InfoSource: {infosource}, OMPtag: {omptag}, Nexthop: {nexthop}"

                if nexthop in sysip_to_hostname:
                    line += f" ({sysip_to_hostname[nexthop]})"
                    device_routes.append(line)

            if device_routes:
                key = f"{local_hostname} ({system_ip})"
                output_dict[key] = device_routes
                print(f"Total route count: {len(device_routes)}")

            print(f"({BLUE}{total - loop_count}{RESET} more devices)")
            loop_count = loop_count + 1

        except Exception as e:
            error_message = f"\n[{local_hostname} ({system_ip})] Error: {str(e)}"
            print(error_message)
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
