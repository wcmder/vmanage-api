import argparse
import json
import csv
import os
import time
from datetime import datetime

from conf import DEFAULT_PROJECT, PROJECT_CONFIG
from sdwan_api import authenticate, api_get_with_backoff


GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"
INFO_TAG = f"{GREEN}[INFO]{RESET}"
WARN_TAG = f"{RED}[WARN]{RESET}"
ERROR_TAG = f"{RED}[ERROR]{RESET}"


def info(message):
    print(f"{INFO_TAG} {message}")


def warn(message):
    print(f"{WARN_TAG} {message}")


def error_text(message):
    return f"{ERROR_TAG} {message}"


WANIF_ENDPOINT = "/dataservice/device/control/waninterface"
SPEED_SESSION_ENDPOINT = "/dataservice/stream/device/speed"
SPEED_START_ENDPOINT = "/dataservice/stream/device/speed/start/{session_id}"
SPEED_DISABLE_ENDPOINT = "/dataservice/stream/device/speed/disable/{session_id}"
SPEED_RESULT_ENDPOINT = "/dataservice/stream/device/speed/{session_id}"
IPERF_DEFAULT_PORT = "80"
RESULT_POLL_INTERVAL_SECONDS = 10
RESULT_POLL_ATTEMPTS = 12
ACTIVE_SPEED_TEST_STATUSES = {
    "start",
    "progress",
    "in_progress",
    "running",
    "pending",
    "queued",
    "initializing",
}
COMPLETED_SPEED_TEST_STATUSES = {
    "completed",
    "complete",
    "success",
    "done",
}
PUBLIC_COLORS = {
    "public-internet",
    "biz-internet",
    "3g",
    "lte",
    "blue",
    "green",
    "red",
    "bronze",
    "silver",
    "gold",
    "custom1",
    "custom2",
    "custom3",
}
PRIVATE_COLORS = {
    "mpls",
    "metro-ethernet",
    "private1",
    "private2",
    "private3",
    "private4",
    "private5",
    "private6",
}
CSV_FIELDS = [
    "source_hostname",
    "source_system_ip",
    "destination_hostname",
    "destination_system_ip",
    "session_id",
    "up_speed (mbps)",
    "down_speed (mbps)",
    "time",
    "error",
]

TIMESTAMP_KEYS = {
    "entry_time",
    "startTime",
    "renewalTime",
}


def fetch_wan_interfaces(session, vmanage_host, system_ip):
    url = f"{vmanage_host.rstrip('/')}{WANIF_ENDPOINT}?deviceId={system_ip}"
    resp = api_get_with_backoff(session, url, timeout=90)

    if not resp:
        raise Exception(f"Failed to fetch WAN interfaces for {system_ip}.")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch WAN interfaces for {system_ip}: "
            f"{resp.status_code}\n{resp.text}"
        )

    try:
        payload = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON received for WAN interfaces from {system_ip}.")

    if "data" not in payload:
        raise Exception(f"Missing 'data' field in WAN interface response from {system_ip}.")

    return payload.get("data", [])


def format_timestamp(value):
    if value in (None, "", "N/A"):
        return value

    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return value


def normalize_result_timestamps(data):
    if isinstance(data, dict):
        normalized = {}
        for key, value in data.items():
            if key in TIMESTAMP_KEYS:
                normalized[key] = format_timestamp(value)
            else:
                normalized[key] = normalize_result_timestamps(value)
        return normalized
    if isinstance(data, list):
        return [normalize_result_timestamps(item) for item in data]
    return data


def prompt_for_device(devices, label):
    while True:
        system_ip = input(f"\nEnter the {label} device system IP: ").strip()
        if not system_ip:
            warn(f"{label.title()} device system IP is required.")
            continue

        for device in devices:
            if device.get("system-ip") == system_ip:
                return device

        warn(f"Could not find {label} device with system IP {system_ip}. Try again.")


def prompt_for_devices(devices, label):
    device_map = {
        device.get("system-ip"): device
        for device in devices
        if device.get("system-ip")
    }

    while True:
        raw_input = input(
            f"\nEnter comma-separated {label} device system IPs: "
        ).strip()
        if not raw_input:
            warn(f"At least one {label} device system IP is required.")
            continue

        requested_ips = [item.strip() for item in raw_input.split(",") if item.strip()]
        if not requested_ips:
            warn(f"At least one {label} device system IP is required.")
            continue

        selected_devices = []
        missing_ips = []
        seen_ips = set()
        for system_ip in requested_ips:
            if system_ip in seen_ips:
                continue
            seen_ips.add(system_ip)
            device = device_map.get(system_ip)
            if device:
                selected_devices.append(device)
            else:
                missing_ips.append(system_ip)

        if missing_ips:
            warn(
                f"Could not find {label} device system IP(s): "
                f"{', '.join(missing_ips)}. Try again."
            )
            continue

        return selected_devices


def choose_circuit(circuits, label):
    if not circuits:
        raise SystemExit(error_text(f"No WAN interfaces found for {label} device."))

    header = f"Available {label} circuits:"
    print(f"\n{header}")
    print("-" * len(header))
    for idx, circuit in enumerate(circuits, start=1):
        print(
            f"{idx} - interface={circuit.get('interface', 'N/A')}, "
            f"color={circuit.get('color', 'N/A')}, "
            f"private-ip={circuit.get('private-ip', 'N/A')}, "
            f"public-ip={circuit.get('public-ip', 'N/A')}, "
            f"state={circuit.get('operation-state', 'N/A')}"
        )

    if len(circuits) == 1:
        info("Only one available, auto selected.")
        return circuits[0]

    while True:
        choice = input(f"Select the {label} circuit by number: ").strip()
        try:
            selected_index = int(choice) - 1
            if 0 <= selected_index < len(circuits):
                return circuits[selected_index]
        except ValueError:
            pass
        warn(f"Invalid {label} circuit selection. Enter a number from 1 to {len(circuits)}.")


def choose_mode():
    while True:
        print("\nSpeed test mode:")
        print("----------------")
        print("1 - Manual destinations")
        print("2 - All destination circuits in the same transport class as the source circuit")
        print("3 - All destination circuits with all colors")
        print("4 - All source circuits to all remote colors")

        choice = input("Select mode: ").strip()
        if choice == "1":
            return "single"
        if choice == "2":
            return "bulk_color"
        if choice == "3":
            return "bulk_all"
        if choice == "4":
            return "bulk_all_sources"
        warn("Invalid mode selection. Enter 1, 2, 3, or 4.")


def build_speed_test_payload(source_device, source_circuit, dest_device, dest_circuit):
    source_ip = get_required_system_ip(source_device, "Source", "sourceIp")
    dest_ip = get_required_system_ip(dest_device, "Destination", "destinationIp")
    source_device_uuid = get_required_device_uuid(source_device, "Source")

    return {
        "sourceIp": source_ip,
        "sourceColor": source_circuit.get("color"),
        "deviceUUID": source_device_uuid,
        "destinationIp": dest_ip,
        "destinationColor": dest_circuit.get("color"),
        "port": IPERF_DEFAULT_PORT,
    }


def run_speed_test(session, vmanage_host, payload, target_hostname):
    session_info = create_speed_test_session(session, vmanage_host, payload)
    session_id = session_info["sessionId"]
    info(f"Speed test session created. sessionId={session_id} ({target_hostname}): status=success")
    session_disabled = False
    try:
        start_info = start_speed_test_session(session, vmanage_host, session_id)
        start_status = extract_speed_test_status(start_info)
        info(
            f"Start response for sessionId={session_id} "
            f"({target_hostname}): status={start_status}"
        )
        if start_status != "success":
            raise Exception(
                f"Speed test start was not successful for session {session_id}. "
                f"status={start_status}"
            )
        result_info = wait_for_speed_test_result(session, vmanage_host, session_id, target_hostname)
        disable_result = disable_speed_test_session(session, vmanage_host, session_id)
        disable_status = extract_speed_test_status(disable_result)
        session_disabled = True
        info(f"Disable response for sessionId={session_id} ({target_hostname}): status={disable_status}")
        return {
            "session_id": session_id,
            "session_info": normalize_result_timestamps(session_info),
            "start_info": start_info,
            "result_info": normalize_result_timestamps(result_info),
        }
    except Exception:
        if not session_disabled:
            try:
                disable_result = disable_speed_test_session(session, vmanage_host, session_id)
                disable_status = extract_speed_test_status(disable_result)
                info(f"Disable response for sessionId={session_id} ({target_hostname}): status={disable_status}")
            except Exception as disable_exc:
                warn(f"Failed to disable sessionId={session_id} after error: {disable_exc}")
        raise


def extract_latest_result_record(result_info):
    if not isinstance(result_info, dict):
        return {}

    data = result_info.get("data")
    if isinstance(data, list) and data:
        last_entry = data[-1]
        if isinstance(last_entry, dict):
            return last_entry
    if isinstance(data, dict):
        return data
    return {}


def build_result_row(source_device, dest_device, test_result=None, error=None):
    latest_result = extract_latest_result_record(test_result.get("result_info", {})) if test_result else {}
    return {
        "source_hostname": source_device.get("host-name", "N/A"),
        "source_system_ip": source_device.get("system-ip", "N/A"),
        "destination_hostname": dest_device.get("host-name", "N/A"),
        "destination_system_ip": dest_device.get("system-ip", "N/A"),
        "session_id": test_result.get("session_id", "") if test_result else "",
        "up_speed (mbps)": latest_result.get("up_speed", ""),
        "down_speed (mbps)": latest_result.get("down_speed", ""),
        "time": latest_result.get("entry_time", ""),
        "error": error or latest_result.get("error", ""),
    }


def print_key_value_block(data):
    if not data:
        return

    key_width = max(len(str(key)) for key in data.keys())
    value_width = max(
        len(str(value))
        for key, value in data.items()
        if "(mbps)" not in str(key) and value not in ("", None)
    ) if data else 0
    for key, value in data.items():
        if str(key) in {"up_speed", "down_speed"} and value not in ("", None):
            value_text = f"{str(value):>{value_width}} mbps"
        else:
            value_text = value
        print(f"{key:<{key_width}} : {value_text}")


def save_results_csv(rows, mode):
    output_dir = "output"
    os.makedirs(output_dir, exist_ok=True)

    now = datetime.now().strftime("%Y%m%d_%H%M")
    mode_label_map = {
        "single": "manual_destinations",
        "bulk_color": "same_transport_class",
        "bulk_all": "all_destination_colors",
        "bulk_all_sources": "all_sources_destination",
    }
    mode_label = mode_label_map.get(mode, mode)
    filename = os.path.join(output_dir, f"speed_test_{mode_label}_{now}.csv")

    with open(filename, "w", newline="") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    info(f"CSV saved: {filename}")


def classify_color(color):
    color_text = (color or "").strip().lower()
    if color_text in PUBLIC_COLORS:
        return "public"
    if color_text in PRIVATE_COLORS:
        return "private"
    return None


def color_matches_source_group(source_color, destination_color):
    source_color_text = (source_color or "").strip().lower()
    destination_color_text = (destination_color or "").strip().lower()
    source_group = classify_color(source_color)
    destination_group = classify_color(destination_color)

    if source_group == "public" and destination_group == "public":
        return True

    if source_group == "private" and destination_group == "private":
        return source_color_text == destination_color_text

    return source_color_text == destination_color_text


def get_required_private_ip(circuit, field_role, target_field):
    private_ip = circuit.get("private-ip")
    interface_name = circuit.get("interface", "N/A")
    color_name = circuit.get("color", "N/A")

    if private_ip:
        return private_ip

    raise SystemExit(
        error_text(
            f"{field_role} circuit {interface_name} ({color_name}) "
            f"requires private-ip for {target_field}, but none was returned."
        )
    )


def get_required_system_ip(device, field_role, target_field):
    system_ip = device.get("system-ip")
    hostname = device.get("host-name", "N/A")

    if system_ip:
        return system_ip

    raise SystemExit(error_text(f"{field_role} device {hostname} has no system-ip for {target_field}."))


def get_required_public_ip(circuit, field_role, target_field):
    public_ip = circuit.get("public-ip")
    interface_name = circuit.get("interface", "N/A")
    color_name = circuit.get("color", "N/A")

    if public_ip:
        return public_ip

    raise SystemExit(
        error_text(
            f"{field_role} circuit {interface_name} ({color_name}) "
            f"requires public-ip for {target_field}, but none was returned."
        )
    )


def get_required_device_uuid(device, field_role):
    device_uuid = device.get("uuid") or device.get("deviceId")
    system_ip = device.get("system-ip", "N/A")
    hostname = device.get("host-name", "N/A")

    if device_uuid:
        return device_uuid

    raise SystemExit(
        error_text(
            f"{field_role} device {hostname} ({system_ip}) "
            f"has no uuid/deviceId value for deviceUUID."
        )
    )


def collect_bulk_destinations(session, vmanage_host, devices, source_device, source_circuit, target_color=None):
    target_color = target_color.strip() if target_color else None
    all_targets = []

    for device in devices:
        personality = (device.get("personality") or "").lower()
        if personality in ["vmanage", "vbond", "vsmart"]:
            continue

        system_ip = device.get("system-ip")
        if not system_ip:
            continue

        try:
            circuits = fetch_wan_interfaces(session, vmanage_host, system_ip)
        except Exception as exc:
            warn(f"Skipping destination inventory for {system_ip}: {exc}")
            continue

        for circuit in circuits:
            if target_color and not color_matches_source_group(target_color, circuit.get("color")):
                continue
            if (
                system_ip == source_device.get("system-ip")
                and circuit.get("interface") == source_circuit.get("interface")
            ):
                continue
            all_targets.append((device, circuit))

    return all_targets


def create_speed_test_session(session, vmanage_host, payload):
    url = f"{vmanage_host.rstrip('/')}{SPEED_SESSION_ENDPOINT}"

    resp = session.post(
        url,
        json=payload,
        verify=False,
        timeout=90,
        allow_redirects=False,
    )

    if resp.status_code != 200:
        try:
            error_body = json.dumps(resp.json())
        except ValueError:
            error_body = resp.text[:500] or resp.reason or "(empty response body)"
        raise Exception(
            f"Failed to create speed test session. HTTP {resp.status_code}: "
            f"{error_body}\nPayload: {json.dumps(payload)}"
        )

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON returned from speed session API: {resp.text[:500]}")

    session_id = data.get("sessionId")
    if not session_id:
        raise Exception(f"Speed session response missing sessionId: {json.dumps(data)[:500]}")

    return data


def start_speed_test_session(session, vmanage_host, session_id):
    url = f"{vmanage_host.rstrip('/')}{SPEED_START_ENDPOINT.format(session_id=session_id)}"
    resp = api_get_with_backoff(session, url, timeout=90)

    if not resp:
        raise Exception(f"Failed to start speed test session {session_id}.")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to start speed test session {session_id}. "
            f"HTTP {resp.status_code}: {resp.text[:500]}"
        )

    try:
        return resp.json()
    except ValueError:
        return {"raw_text": resp.text}


def get_speed_test_result(session, vmanage_host, session_id):
    url = f"{vmanage_host.rstrip('/')}{SPEED_RESULT_ENDPOINT.format(session_id=session_id)}"
    resp = api_get_with_backoff(session, url, timeout=90)

    if resp is None:
        raise Exception(f"Failed to fetch speed test result for session {session_id}.")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch speed test result for session {session_id}. "
            f"HTTP {resp.status_code}: {resp.text[:500]}"
        )

    try:
        return resp.json()
    except ValueError:
        return {"raw_text": resp.text}


def disable_speed_test_session(session, vmanage_host, session_id):
    url = f"{vmanage_host.rstrip('/')}{SPEED_DISABLE_ENDPOINT.format(session_id=session_id)}"
    resp = api_get_with_backoff(session, url, timeout=90)

    if resp is None:
        raise Exception(f"Failed to disable speed test session {session_id}.")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to disable speed test session {session_id}. "
            f"HTTP {resp.status_code}: {resp.text[:500]}"
        )

    try:
        return resp.json()
    except ValueError:
        return {"raw_text": resp.text}


def extract_speed_test_status(status_info):
    if isinstance(status_info, dict):
        data = status_info.get("data")
        if isinstance(data, dict):
            return str(data.get("status", "unknown")).strip().lower()
        if isinstance(data, list) and data:
            last_entry = data[-1]
            if isinstance(last_entry, dict):
                return str(last_entry.get("status", "unknown")).strip().lower()
        if isinstance(data, list) and not data:
            return "pending_data"
        top_level_status = status_info.get("status")
        if top_level_status not in (None, ""):
            return str(top_level_status).strip().lower()
        return "unknown"
    return "unknown"


def wait_for_speed_test_result(session, vmanage_host, session_id, target_hostname):
    last_result = None

    for attempt in range(1, RESULT_POLL_ATTEMPTS + 1):
        last_result = get_speed_test_result(session, vmanage_host, session_id)
        status = extract_speed_test_status(last_result)
        info(
            f"Result poll {attempt}/{RESULT_POLL_ATTEMPTS} "
            f"for sessionId={session_id} ({target_hostname}): status={status}"
        )

        if status == "pending_data":
            if attempt < RESULT_POLL_ATTEMPTS:
                time.sleep(RESULT_POLL_INTERVAL_SECONDS)
                continue

        if status in COMPLETED_SPEED_TEST_STATUSES:
            return last_result

        if status not in ACTIVE_SPEED_TEST_STATUSES:
            return last_result

        if attempt < RESULT_POLL_ATTEMPTS:
            time.sleep(RESULT_POLL_INTERVAL_SECONDS)

    warn(
        f"Speed test session {session_id} did not complete after "
        f"{RESULT_POLL_ATTEMPTS} polls. Disabling session."
    )
    disable_result = disable_speed_test_session(session, vmanage_host, session_id)
    disable_status = extract_speed_test_status(disable_result)
    info(f"Disable response for sessionId={session_id}: status={disable_status}")
    raise Exception(
        f"Speed test session {session_id} remained in active state "
        f"after {RESULT_POLL_ATTEMPTS} polls and was disabled."
    )


def main():
    parser = argparse.ArgumentParser(description="Create and start SD-WAN speed test sessions")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print detailed payloads during speed test execution",
    )
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(error_text(f"Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}"))
        return

    config = PROJECT_CONFIG[project]
    info(f"Using project: {project}")

    session, devices = authenticate(config)

    source_device = prompt_for_device(devices, "source")
    source_circuits = fetch_wan_interfaces(session, config["vmanage_host"], source_device.get("system-ip"))
    mode = choose_mode()
    source_circuit = None
    if mode != "bulk_all_sources":
        source_circuit = choose_circuit(source_circuits, "source")
    result_rows = []

    if mode == "single":
        dest_devices = prompt_for_devices(devices, "destination")
        jobs = []
        for dest_device in dest_devices:
            try:
                dest_circuits = fetch_wan_interfaces(
                    session,
                    config["vmanage_host"],
                    dest_device.get("system-ip"),
                )
                dest_label = (
                    f"destination for {dest_device.get('host-name', 'Unknown')} "
                    f"({dest_device.get('system-ip', 'N/A')})"
                )
                dest_circuit = choose_circuit(dest_circuits, dest_label)
                jobs.append((source_circuit, dest_device, dest_circuit))
            except (Exception, SystemExit) as exc:
                warn(
                    f"Skipping destination {dest_device.get('host-name', 'Unknown')} "
                    f"({dest_device.get('system-ip', 'N/A')}): {exc}"
                )
                continue
        if not jobs:
            print(error_text("No usable destination devices were available."))
            return
    elif mode == "bulk_color":
        default_color = source_circuit.get("color", "")
        target_color = default_color
        targets = collect_bulk_destinations(
            session,
            config["vmanage_host"],
            devices,
            source_device,
            source_circuit,
            target_color,
        )
        if not targets:
            print(error_text(f"No destination circuits found for source color '{target_color}'."))
            return
        jobs = [(source_circuit, dest_device, dest_circuit) for dest_device, dest_circuit in targets]

        source_group = classify_color(target_color)
        if source_group:
            info(
                f"Found {len(targets)} destination circuit(s) in the "
                f"'{source_group}' transport class for source color '{target_color}':"
            )
        else:
            info(f"Found {len(targets)} destination circuit(s) with color '{target_color}':")
        for idx, (dest_device, dest_circuit) in enumerate(targets, start=1):
            print(
                f"  {idx}. {dest_device.get('host-name', 'Unknown')} "
                f"({dest_device.get('system-ip', 'N/A')}) "
                f"interface={dest_circuit.get('interface', 'N/A')} "
                f"color={dest_circuit.get('color', 'N/A')}"
            )
    elif mode == "bulk_all":
        targets = collect_bulk_destinations(
            session,
            config["vmanage_host"],
            devices,
            source_device,
            source_circuit,
        )
        if not targets:
            print(error_text("No destination circuits found."))
            return
        jobs = [(source_circuit, dest_device, dest_circuit) for dest_device, dest_circuit in targets]

        info(f"Found {len(targets)} destination circuit(s) across all colors:")
        for idx, (dest_device, dest_circuit) in enumerate(targets, start=1):
            print(
                f"  {idx}. {dest_device.get('host-name', 'Unknown')} "
                f"({dest_device.get('system-ip', 'N/A')}) "
                f"interface={dest_circuit.get('interface', 'N/A')} "
                f"color={dest_circuit.get('color', 'N/A')}"
            )
    else:
        jobs = []
        for src_index, src_circuit in enumerate(source_circuits, start=1):
            targets = collect_bulk_destinations(
                session,
                config["vmanage_host"],
                devices,
                source_device,
                src_circuit,
            )
            if not targets:
                warn(
                    f"No destination circuits found for source circuit "
                    f"{src_circuit.get('interface', 'N/A')} ({src_circuit.get('color', 'N/A')})."
                )
                continue

            info(
                f"Source circuit {src_index}/{len(source_circuits)} "
                f"{src_circuit.get('interface', 'N/A')} ({src_circuit.get('color', 'N/A')}) "
                f"has {len(targets)} destination circuit(s) across all colors:"
            )
            for idx, (dest_device, dest_circuit) in enumerate(targets, start=1):
                print(
                    f"  {idx}. {dest_device.get('host-name', 'Unknown')} "
                    f"({dest_device.get('system-ip', 'N/A')}) "
                    f"interface={dest_circuit.get('interface', 'N/A')} "
                    f"color={dest_circuit.get('color', 'N/A')}"
                )
                jobs.append((src_circuit, dest_device, dest_circuit))

        if not jobs:
            print(error_text("No destination circuits found for any source circuit."))
            return

    confirm = input("\nType 'yes' to create and start the speed test: ").strip().lower()
    if confirm != "yes":
        info("Speed test cancelled.")
        return

    for index, (job_source_circuit, dest_device, dest_circuit) in enumerate(jobs, start=1):
        try:
            payload = build_speed_test_payload(source_device, job_source_circuit, dest_device, dest_circuit)
            info(f"Running speed test {index}/{len(jobs)}")
            if args.debug:
                print(json.dumps(payload, indent=2))
            test_result = run_speed_test(
                session,
                config["vmanage_host"],
                payload,
                dest_device.get("host-name", "Unknown"),
            )
            info(
                f"Speed test completed. sessionId={test_result['session_id']} "
                f"({dest_device.get('host-name', 'Unknown')})"
            )
            result_row = build_result_row(source_device, dest_device, test_result=test_result)
            result_summary = {
                "up_speed": result_row.get("up_speed (mbps)", ""),
                "down_speed": result_row.get("down_speed (mbps)", ""),
            }
            info(
                f"Speed test result. "
                f"({source_device.get('host-name', 'Unknown')} | {dest_device.get('host-name', 'Unknown')})"
            )
            print_key_value_block(result_summary)
            result_rows.append(result_row)
        except (Exception, SystemExit) as exc:
            print(error_text(str(exc)))
            result_rows.append(build_result_row(source_device, dest_device, error=str(exc)))

        if index < len(jobs):
            print()

    save_results_csv(result_rows, mode)


if __name__ == "__main__":
    main()
