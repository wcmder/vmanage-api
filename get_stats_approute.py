#!/usr/bin/env python3
import argparse
from output_paths import output_subfolder
import csv
import json
import os
import re
import time
from datetime import datetime

from conf import DEFAULT_PROJECT, PROJECT_CONFIG
from sdwan_api import authenticate, prompt_for_system_ip_filter


APPROUTE_TUNNEL_SUMMARY_ENDPOINT = "/dataservice/statistics/approute/device/tunnel/summary"
APPROUTE_TUNNEL_DETAIL_ENDPOINT = "/dataservice/statistics/approute/device/tunnels"
TUNNEL_NAME_RE = re.compile(
    r"^(?P<local_ip>\d+\.\d+\.\d+\.\d+):(?P<local_color>.+)-"
    r"(?P<remote_ip>\d+\.\d+\.\d+\.\d+):(?P<remote_color>.+)$"
)


def format_time(value):
    if value in (None, ""):
        return "N/A"

    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return str(value)

    try:
        return datetime.fromtimestamp(timestamp / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return str(value)


def build_time_rule(time_operator, time_value):
    if time_operator == "between":
        end_time = int(time.time() * 1000)
        start_time = end_time - (int(time_value) * 60 * 1000)
        return {
            "field": "entry_time",
            "operator": "between",
            "type": "date",
            "value": [str(start_time), str(end_time)],
        }

    return {
        "field": "entry_time",
        "operator": time_operator,
        "type": "date",
        "value": [str(time_value)],
    }


def build_query(system_ips, time_operator, time_value):
    return {
        "query": {
            "condition": "AND",
            "rules": [
                build_time_rule(time_operator, time_value),
                {
                    "field": "vdevice_name",
                    "operator": "in",
                    "type": "string",
                    "value": system_ips,
                },
            ],
        }
    }


def get_approute_tunnel_stats(session, vmanage_host, endpoint, system_ips, time_operator, time_value, label):
    url = f"{vmanage_host.rstrip('/')}{endpoint}"
    query = build_query(system_ips, time_operator, time_value)
    try:
        resp = session.get(
            url,
            params={"query": json.dumps(query)},
            verify=False,
            timeout=90,
            allow_redirects=False,
        )
    except Exception as e:
        raise Exception(f"Request error while fetching app-route tunnel {label}: {e}")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch app-route tunnel {label}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )

    try:
        return resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON while fetching app-route tunnel {label}: {resp.text[:500]}")


def row_value(row, key):
    value = row.get(key, "N/A")
    if value in (None, ""):
        return "N/A"
    return value


def prompt_remote_hostname_filter():
    value = input("\nEnter comma-separated remote hostname (partial ok, blank for all): ").strip()
    filters = [item.strip().lower() for item in value.split(",") if item.strip()]
    if filters:
        print(f"[INFO] Filtering remote hostname by: {', '.join(filters)}")
    return filters


def response_rows(data):
    rows = data
    if isinstance(data, dict):
        rows = data.get("data", [])
    if not isinstance(rows, list):
        raise Exception(f"Unexpected response shape: {type(data).__name__}")
    return rows


def is_zero_value(value):
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def is_zero_metric_summary_row(row):
    return (
        is_zero_value(row.get("loss_percentage"))
        and is_zero_value(row.get("latency"))
        and is_zero_value(row.get("jitter"))
    )


def device_hostname(device):
    return (
        device.get("host-name")
        or device.get("host_name")
        or device.get("hostname")
        or device.get("name")
    )


def build_hostname_map(devices):
    hostnames = {}
    for device in devices:
        system_ip = device.get("system-ip") or device.get("system_ip")
        hostname = device_hostname(device)
        if system_ip and hostname:
            hostnames[system_ip] = hostname
    return hostnames


def translate_tunnel_endpoint(endpoint, hostname_by_system_ip):
    if ":" not in endpoint:
        return hostname_by_system_ip.get(endpoint, endpoint)

    system_ip, color = endpoint.split(":", 1)
    hostname = hostname_by_system_ip.get(system_ip, system_ip)
    return f"{hostname}:{color}"


def parse_tunnel_name(tunnel_name):
    match = TUNNEL_NAME_RE.match(str(tunnel_name))
    if not match:
        return None
    return match.groupdict()


def system_ip_from_tunnel_name(tunnel_name):
    parsed = parse_tunnel_name(tunnel_name)
    if parsed:
        return parsed["local_ip"]

    local_endpoint = str(tunnel_name).split("-", 1)[0]
    return local_endpoint.split(":", 1)[0]


def endpoint_from_fields(row, system_ip_key, color_key, hostname_by_system_ip):
    system_ip = row.get(system_ip_key)
    color = row.get(color_key)
    if not system_ip:
        return None

    hostname = hostname_by_system_ip.get(system_ip, system_ip)
    if color not in (None, "", "N/A"):
        return f"{hostname}:{color}"
    return hostname


def translate_tunnel_name(tunnel_name, hostname_by_system_ip):
    parsed = parse_tunnel_name(tunnel_name)
    if not parsed:
        tunnel_name = str(tunnel_name)
        endpoints = tunnel_name.split("-", 1)
        if len(endpoints) != 2:
            return tunnel_name, "N/A"

        local = translate_tunnel_endpoint(endpoints[0], hostname_by_system_ip)
        remote = translate_tunnel_endpoint(endpoints[1], hostname_by_system_ip)
        return local, remote

    local_hostname = hostname_by_system_ip.get(parsed["local_ip"], parsed["local_ip"])
    remote_hostname = hostname_by_system_ip.get(parsed["remote_ip"], parsed["remote_ip"])
    local = f"{local_hostname}:{parsed['local_color']}"
    remote = f"{remote_hostname}:{parsed['remote_color']}"
    return local, remote


def detail_tunnel_endpoints(row, hostname_by_system_ip):
    local = endpoint_from_fields(row, "local_system_ip", "local_color", hostname_by_system_ip)
    remote = endpoint_from_fields(row, "remote_system_ip", "remote_color", hostname_by_system_ip)
    if local and remote:
        return local, remote

    return translate_tunnel_name(row_value(row, "name"), hostname_by_system_ip)


def summary_output_rows(data, hostname_by_system_ip):
    output_rows = []
    for row in response_rows(data):
        if is_zero_metric_summary_row(row):
            continue
        local, remote = translate_tunnel_name(row_value(row, "name"), hostname_by_system_ip)
        output_rows.append(
            {
                "local_system_ip": system_ip_from_tunnel_name(row_value(row, "name")),
                "local": local,
                "remote": remote,
                "loss_pct": row_value(row, "loss_percentage"),
                "latency_ms": row_value(row, "latency"),
                "jitter_ms": row_value(row, "jitter"),
                "rx_octets": row_value(row, "rx_octets"),
                "tx_octets": row_value(row, "tx_octets"),
                "class": row_value(row, "app_probe_class"),
            }
        )
    return output_rows


def detail_output_rows(data, hostname_by_system_ip):
    output_rows = []
    for row in response_rows(data):
        if str(row.get("state", "")).strip().lower() == "down":
            continue
        local, remote = detail_tunnel_endpoints(row, hostname_by_system_ip)
        output_rows.append(
            {
                "local_system_ip": row.get("local_system_ip") or system_ip_from_tunnel_name(row_value(row, "name")),
                "entry_time": format_time(row.get("entry_time")),
                "local": local,
                "remote": remote,
                "fec_r_t": f"{row_value(row, 'fec_re')}/{row_value(row, 'fec_tx')}",
                "state": row_value(row, "state"),
                "total_pks": row_value(row, "total"),
                "loss_pks": row_value(row, "loss"),
                "latency_ms": row_value(row, "latency"),
                "jitter_ms": row_value(row, "jitter"),
            }
        )
    return output_rows


def filter_remote_rows(rows, remote_filters):
    if not remote_filters:
        return rows

    return [
        row
        for row in rows
        if any(remote_filter in str(row.get("remote", "")).lower() for remote_filter in remote_filters)
    ]


def dynamic_column_width(rows, key, header):
    longest_value = max(
        [len(str(row.get(key, ""))) for row in rows] + [len(header)]
    )
    return longest_value + 3


def print_tunnel_summary(rows):

    print(f"\n[INFO] Retrieved {len(rows)} app-route tunnel summary row(s)")
    if not rows:
        return
    local_width = dynamic_column_width(rows, "local", "Local")
    remote_width = dynamic_column_width(rows, "remote", "Remote")

    header = (
        f"{'Local':{local_width}} {'Remote':{remote_width}} {'Loss(%)':>8} {'Latency(ms)':>12} "
        f"{'Jitter(ms)':>11} {'RX Octets':>12} {'TX Octets':>12} {'Class':18}"
    )
    print("\n" + header)
    print("-" * len(header))

    for row in rows:
        print(
            f"{row['local']:{local_width}} "
            f"{row['remote']:{remote_width}} "
            f"{str(row['loss_pct']):>8} "
            f"{str(row['latency_ms']):>12} "
            f"{str(row['jitter_ms']):>11} "
            f"{str(row['rx_octets']):>12} "
            f"{str(row['tx_octets']):>12} "
            f"{str(row['class'])[:18]:18}"
        )


def print_tunnel_detail(rows):

    print(f"\n[INFO] Retrieved {len(rows)} app-route tunnel detail row(s)")
    if not rows:
        return
    local_width = dynamic_column_width(rows, "local", "Local")
    remote_width = dynamic_column_width(rows, "remote", "Remote")

    header = (
        f"{'Entry Time':19} {'Local':{local_width}} {'Remote':{remote_width}} {'FEC R/T':>9} {'State':8} "
        f"{'Total(pks)':>10} {'Loss(pks)':>10} {'Latency(ms)':>12} {'Jitter(ms)':>11}"
    )
    print("\n" + header)
    print("-" * len(header))

    for row in rows:
        print(
            f"{row['entry_time']:19} "
            f"{row['local']:{local_width}} "
            f"{row['remote']:{remote_width}} "
            f"{row['fec_r_t'][:9]:>9} "
            f"{str(row['state'])[:8]:8} "
            f"{str(row['total_pks']):>10} "
            f"{str(row['loss_pks']):>10} "
            f"{str(row['latency_ms']):>12} "
            f"{str(row['jitter_ms']):>11}"
        )


def safe_filename_part(value):
    return "".join(
        char if char.isalnum() or char in ("-", "_", ".") else "_"
        for char in str(value)
    ).strip("_") or "unknown"


def save_csv(rows, fieldnames, system_ips, hostname_by_system_ip, output_dir="output"):
    os.makedirs(output_dir, exist_ok=True)

    rows_by_system_ip = {}
    for row in rows:
        local_system_ip = row.get("local_system_ip") or "unknown"
        rows_by_system_ip.setdefault(local_system_ip, []).append(row)

    if not rows_by_system_ip:
        rows_by_system_ip = {system_ip: [] for system_ip in system_ips}

    for system_ip, local_rows in rows_by_system_ip.items():
        hostname = hostname_by_system_ip.get(system_ip, system_ip)
        filename = os.path.join(
            output_dir,
            f"{safe_filename_part(hostname)}_approute_stat.csv",
        )
        with open(filename, "w", newline="") as outfile:
            writer = csv.DictWriter(outfile, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(local_rows)
        print(f"\n[INFO] CSV saved: {filename}")


def main():
    parser = argparse.ArgumentParser(
        description="Fetch app-route tunnel summary stats by system IP"
    )
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    parser.add_argument("--hours", type=int, default=24, help="Look back this many hours (default: 24)")
    parser.add_argument(
        "--minutes",
        type=int,
        help="Look back this many minutes; overrides --hours",
    )
    parser.add_argument(
        "--detail",
        action="store_true",
        help="Use /statistics/approute/device/tunnels and print detail tunnel rows",
    )
    parser.add_argument(
        "--out",
        nargs="?",
        const=output_subfolder("."),
        type=output_subfolder,
        metavar="FOLDER",
        help="Save CSV per local hostname under output/FOLDER (bare --out uses output/)",
    )
    args = parser.parse_args()

    if args.hours <= 0:
        print("[ERROR] --hours must be greater than 0.")
        return
    if args.minutes is not None and args.minutes <= 0:
        print("[ERROR] --minutes must be greater than 0.")
        return

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    if args.minutes is not None:
        time_operator = "between"
        time_value = args.minutes
        time_label = f"last {args.minutes} minute(s)"
    else:
        time_operator = "last_n_hours"
        time_value = args.hours
        time_label = f"last {args.hours} hour(s)"

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    try:
        session, devices = authenticate(config)
        hostname_by_system_ip = build_hostname_map(devices)
        system_ip_filter = prompt_for_system_ip_filter(devices)
        remote_filters = prompt_remote_hostname_filter()
        if system_ip_filter:
            system_ips = sorted(system_ip_filter)
        else:
            system_ips = sorted(
                device.get("system-ip")
                for device in devices
                if device.get("system-ip")
            )
        mode = "detail" if args.detail else "summary"
        endpoint = APPROUTE_TUNNEL_DETAIL_ENDPOINT if args.detail else APPROUTE_TUNNEL_SUMMARY_ENDPOINT
        print(
            f"\n[INFO] Fetching app-route tunnel {mode} for "
            f"{', '.join(system_ips)} from {time_label}"
        )
        data = get_approute_tunnel_stats(
            session,
            config["vmanage_host"],
            endpoint,
            system_ips,
            time_operator,
            time_value,
            mode,
        )
        if args.detail:
            output_rows = detail_output_rows(data, hostname_by_system_ip)
            output_rows = filter_remote_rows(output_rows, remote_filters)
            print_tunnel_detail(output_rows)
            fieldnames = [
                "entry_time",
                "local",
                "remote",
                "fec_r_t",
                "state",
                "total_pks",
                "loss_pks",
                "latency_ms",
                "jitter_ms",
            ]
        else:
            output_rows = summary_output_rows(data, hostname_by_system_ip)
            output_rows = filter_remote_rows(output_rows, remote_filters)
            print_tunnel_summary(output_rows)
            fieldnames = [
                "local",
                "remote",
                "loss_pct",
                "latency_ms",
                "jitter_ms",
                "rx_octets",
                "tx_octets",
                "class",
            ]
        if args.out:
            save_csv(output_rows, fieldnames, system_ips, hostname_by_system_ip, output_dir=args.out)
    except Exception as e:
        print(f"[ERROR] {e}")


if __name__ == "__main__":
    main()
