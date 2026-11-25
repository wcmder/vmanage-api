import argparse
import csv
import ipaddress
from output_paths import add_output_argument
import json
import os
from datetime import datetime

from conf import DEFAULT_PROJECT, PROJECT_CONFIG
from sdwan_api import authenticate, get_bfd_sessions, run_loop


BLUE = "\033[34m"
GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"


def format_timestamp(value):
    if value in (None, "", "N/A"):
        return "N/A"

    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value)


def prompt_prefix():
    prefix = input("Enter prefix for the result file (pre/post/info) [info]: ").strip().lower() or "info"
    if prefix not in ("pre", "post", "info"):
        print(f"⚠️  You entered '{prefix}', which is not 'pre', 'post', or 'info'.")
        confirm = input(
            "Are you sure you want to continue with this prefix? "
            "(press Enter to continue or type a new prefix): "
        ).strip().lower()
        if confirm:
            prefix = confirm
    return prefix


def load_system_ips_csv(path):
    """Load a nonempty system_ip selection; never fall back to all devices."""
    system_ips = set()
    try:
        with open(path, newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            if not reader.fieldnames or "system_ip" not in reader.fieldnames:
                raise ValueError("CSV must contain a 'system_ip' column")
            for row_number, row in enumerate(reader, start=2):
                value = (row.get("system_ip") or "").strip()
                if not value:
                    continue
                try:
                    system_ips.add(str(ipaddress.ip_address(value)))
                except ValueError as exc:
                    raise ValueError(f"Invalid system_ip on CSV row {row_number}: {value}") from exc
        if not system_ips:
            raise ValueError("CSV contains no system IPs")
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return system_ips


def parse_peer_cidr(value):
    try:
        if "/" not in value:
            raise ValueError("include a prefix length, e.g. 10.0.0.0/8")
        return ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid peer CIDR '{value}': {exc}") from exc


def all_peers_in_cidr(sessions, network):
    """Require at least one up peer, with every up peer inside the network."""
    up_sessions = [
        peer for peer in sessions
        if str(peer.get("state", "")).strip().lower() == "up"
    ]
    if not up_sessions:
        return False
    for peer in up_sessions:
        try:
            address = ipaddress.ip_address(str(peer.get("dst-ip", "")).strip())
        except ValueError:
            return False
        if address.is_unspecified or address not in network:
            return False
    return True


def parse_peer_site_ids(value):
    """Validate a comma-separated list of SD-WAN site IDs."""
    site_ids = set()
    for item in value.split(","):
        item = item.strip()
        if not item.isascii() or not item.isdecimal() or not 0 <= int(item) <= 4294967295:
            raise argparse.ArgumentTypeError("Site IDs must be comma-separated integers from 0 to 4294967295")
        site_ids.add(str(int(item)))
    return site_ids


def all_up_peers_in_site_ids(sessions, site_ids):
    """Require at least one UP peer and match every UP peer's remote site-id."""
    up_sessions = [
        peer for peer in sessions
        if str(peer.get("state", "")).strip().lower() == "up"
    ]
    if not up_sessions:
        return False
    for peer in up_sessions:
        value = str(peer.get("site-id", "")).strip()
        if not value.isascii() or not value.isdecimal():
            return False
        if str(int(value)) not in site_ids:
            return False
    return True


def build_originator_hostname_map(devices):
    originator_to_hostname = {}
    for device in devices:
        sys_ip = device.get("system-ip")
        hostname = device.get("host-name", "Unknown")
        if sys_ip:
            originator_to_hostname[sys_ip] = hostname
    return originator_to_hostname


def run_once(args, session, devices, config, originator_to_hostname):
    prefix = prompt_prefix()

    if args.sys_ip is not None:
        filtered_sys_ips = args.sys_ip
        print(f"[INFO] Using {len(filtered_sys_ips)} system IP(s) from CSV.")
    else:
        filter_input = input("Enter comma-separated system IPs to include (leave blank for all): ").strip()
        filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",") if ip.strip()) if filter_input else None

    restricted_output = args.restricted and filtered_sys_ips
    if args.restricted and not filtered_sys_ips:
        print("[WARN] Restricted output requires specific system IPs. Ignoring -r.")

    output_dir = args.out
    os.makedirs(output_dir, exist_ok=True)
    now_time = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.count_peers:
        now = "M_" + now_time
    else:
        now = now_time
    filename = os.path.join(output_dir, f"{prefix}_bfd_sessions_{now}.json")
    error_log = os.path.join(output_dir, f"errors_bfd_{now}.txt")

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
            print("SKIP controller")
            continue

        system_ip = device.get("system-ip")
        if filtered_sys_ips and system_ip not in filtered_sys_ips:
            continue

        hostname = device.get("host-name", "Unknown")
        print(f"\n--- Fetching BFD sessions from {hostname} ({system_ip}) ---")

        try:
            bfd_data = get_bfd_sessions(session, system_ip, config["vmanage_host"])
            if args.only_peer_cidr is not None and not all_peers_in_cidr(bfd_data, args.only_peer_cidr):
                print(
                    f"[SKIP] {hostname} ({system_ip}): not all UP BFD peer dst-ip values "
                    f"are within {args.only_peer_cidr} (or no UP peers were returned)."
                )
                loop_count += 1
                continue
            if args.only_peer_sid is not None and not all_up_peers_in_site_ids(bfd_data, args.only_peer_sid):
                print(
                    f"[SKIP] {hostname} ({system_ip}): not all UP BFD peers match "
                    f"site IDs {','.join(sorted(args.only_peer_sid, key=int))} "
                    "(or no UP peers were returned)."
                )
                loop_count += 1
                continue
            if restricted_output:
                display_bfd_data = [
                    session for session in bfd_data
                    if session.get("system-ip") in filtered_sys_ips
                ]
                print(
                    f"{len(bfd_data)} BFD session(s) found, "
                    f"{len(display_bfd_data)} restricted peer match(es)",
                    end=" ",
                )
            else:
                display_bfd_data = bfd_data
                print(f"{len(bfd_data)} BFD session(s) found", end=" ")

            up_count = 0
            down_count = 0

            peer_counts = {}
            if args.count_peers:
                for each in display_bfd_data:
                    peer = each.get("dst-ip", "N/A")
                    peer_counts[peer] = peer_counts.get(peer, 0) + 1

            session_lines = []
            for bfd_session in display_bfd_data:
                peer = bfd_session.get("dst-ip", "N/A")
                originator = bfd_session.get("system-ip", "N/A")
                local_color = bfd_session.get("local-color", "N/A")
                state = bfd_session.get("state", "N/A").lower()
                site_id = bfd_session.get("site-id", "N/A")
                color = bfd_session.get("color", "N/A")
                protocol = bfd_session.get("proto", "N/A")
                uptime_date = format_timestamp(bfd_session.get("uptime-date", "N/A"))
                origin_hostname = originator_to_hostname.get(originator, "Unknown")

                if state == "up":
                    up_count += 1
                elif state == "down":
                    down_count += 1

                count = peer_counts.get(peer, 0)
                count_str = f"   (BFD IP matched: {count})" if args.count_peers and count > 1 else ""
                line = (
                    f"State: {state}, Peer: {peer} ({origin_hostname}) {color}, "
                    f"Local Color: {local_color}, Protocol: {protocol}, "
                    f"Site-ID: {site_id}, Uptime-Date: {uptime_date}{count_str}"
                )

                if args.count_peers:
                    if "BFD" in count_str:
                        session_lines.append(line)
                else:
                    session_lines.append(line)

            print_line = f"-> Up: {GREEN}{up_count}{RESET}, Down: {RED}{down_count}{RESET}"
            first_line = f"-> Up: {up_count}, Down: {down_count}"
            print(print_line)
            print(f"({BLUE}{total - loop_count}{RESET} more devices)")
            loop_count = loop_count + 1

            if session_lines:
                session_lines.sort()
                session_lines.insert(0, first_line)
                output_dict[f"{hostname} ({system_ip})"] = session_lines

        except Exception as e:
            msg = f"\n[{hostname} ({system_ip})] Error: {str(e)}"
            print(msg.split("\n")[1])
            errors.append(msg)
            loop_count = loop_count + 1

    if errors:
        with open(error_log, "w") as f:
            for err in errors:
                f.write(err + "\n")
        print(f"\nLogged {len(errors)} errors to '{error_log}'")

    if output_dict:
        with open(filename, "w") as f:
            json.dump(output_dict, f, indent=2)
        print(f"\nSaved BFD sessions for {len(output_dict)} devices to '{filename}'")
    else:
        print("\nNo BFD sessions collected. Nothing saved.")


def main():
    parser = argparse.ArgumentParser(description="Fetch BFD sessions from vManage")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    parser.add_argument("-m", "--count-peers", action="store_true", help="Show count of each dst-ip (peer)")
    parser.add_argument(
        "--sys-ip", type=load_system_ips_csv, metavar="FILE.csv",
        help="Read all IPs from the CSV system_ip column instead of prompting (also used by -r)",
    )
    parser.add_argument(
        "--only-peer-cidr", type=parse_peer_cidr, metavar="CIDR",
        help="Keep a router only if it has UP BFD peers and every UP peer dst-ip is within this CIDR; down peers are ignored; checked before -r",
    )
    parser.add_argument(
        "--only-peer-sid", type=parse_peer_site_ids, metavar="SITE_ID_LIST",
        help="Keep a router only if it has UP BFD peers and every UP peer site-id is in this comma-separated list; down peers are ignored",
    )
    parser.add_argument(
        "-r",
        "--restricted",
        action="store_true",
        help="When system IPs are provided, only output BFD peers in that same list",
    )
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
        "\nRepeat BFD session collection? (y/N): ",
    )


if __name__ == "__main__":
    main()
