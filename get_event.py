import argparse
import json
import os
from datetime import datetime

from conf import PROJECT_CONFIG
from sdwan_api import authenticate, api_get_with_backoff


CUSTOM_EVENT_TABLE = [
    "bfd-state-change",
    "interface-state-change",
    "control-connection-state-change",
]


def prompt_required(prompt):
    while True:
        value = input(prompt).strip()
        if value:
            return value
        print("[WARN] This value is required.")


def prompt_system_ips():
    while True:
        value = input("\nEnter system_ip(s), comma-separated: ").strip()
        system_ips = [item.strip() for item in value.split(",") if item.strip()]
        if system_ips:
            return system_ips
        print("[WARN] At least one system_ip is required.")


def get_event_types(session, vmanage_host):
    url = f"{vmanage_host.rstrip('/')}/dataservice/event/types/keyvalue"
    resp = api_get_with_backoff(session, url, timeout=60)

    if resp is None:
        raise Exception("No response while fetching event types.")
    if resp.status_code != 200:
        raise Exception(f"Failed to fetch event types. HTTP {resp.status_code}: {resp.text}")

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON while fetching event types: {resp.text[:500]}")

    event_types = []
    for item in data.get("data", []):
        event_type = item.get("value") or item.get("key")
        if event_type and event_type not in event_types:
            event_types.append(event_type)

    return sorted(event_types)


def print_all_event_types_reference(event_types):
    if not event_types:
        print("\n[INFO] vManage did not return any event-type reference data.")
        return

    print("\nAll vManage event-types reference:")
    print("----------------------------------")
    for idx, event_type in enumerate(event_types, 1):
        print(f"{idx:3} - {event_type}")


def choose_event_type(event_types=None, show_all_reference=False):
    event_types = event_types or []
    available_event_types = set(event_types)
    custom_events = CUSTOM_EVENT_TABLE

    if show_all_reference:
        print_all_event_types_reference(event_types)

    print("\nSelect event-type:")
    print("------------------")
    for idx, event in enumerate(custom_events, 1):
        status = ""
        if available_event_types and event not in available_event_types:
            status = " [not in vManage event list]"
        print(f"{idx} - {event}{status}")

    while True:
        choice = input("\nEnter number or event-type: ").strip()
        if not choice:
            print("[WARN] Event-type is required.")
            continue

        if choice.isdigit():
            selected_index = int(choice) - 1
            if 0 <= selected_index < len(custom_events):
                return custom_events[selected_index]

        if choice in custom_events:
            return choice

        print("[WARN] Invalid event-type selection.")


def build_event_query(system_ips, event_type, time_operator, time_value, page_size):
    return {
        "query": {
            "condition": "AND",
            "rules": [
                {
                    "field": "entry_time",
                    "operator": time_operator,
                    "type": "date",
                    "value": [str(time_value)],
                },
                {
                    "field": "system_ip",
                    "operator": "in",
                    "type": "string",
                    "value": system_ips,
                },
                {
                    "field": "eventname",
                    "operator": "in",
                    "type": "string",
                    "value": [event_type],
                },
            ],
        },
        "size": page_size,
    }


def get_events(session, vmanage_host, system_ips, event_type, time_operator, time_value, page_size):
    url = f"{vmanage_host.rstrip('/')}/dataservice/event/page"
    payload = build_event_query(system_ips, event_type, time_operator, time_value, page_size)

    try:
        resp = session.post(
            url,
            params={
                "count": page_size,
            },
            json=payload,
            verify=False,
            timeout=90,
            allow_redirects=False,
        )
    except Exception as e:
        raise Exception(f"Request error while fetching events: {e}")

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch events. HTTP {resp.status_code}: {resp.text}")

    try:
        return resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON while fetching events: {resp.text[:500]}")


def safe_filename_part(value):
    return "".join(
        char if char.isalnum() or char in ("-", "_", ".") else "_"
        for char in str(value)
    ).strip("_") or "unknown"


def save_event_json(data, event_type, time_filename_part):
    output_dir = "output"
    os.makedirs(output_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    events = data.get("data", [])
    page_info = data.get("pageInfo", {})

    events_by_host = {}
    for event in events:
        hostname = event.get("host_name") or event.get("system_ip") or "unknown"
        events_by_host.setdefault(hostname, []).append(event)

    if not events_by_host:
        events_by_host["none"] = []

    saved_files = []
    for hostname, host_events in events_by_host.items():
        formatted_events = []
        for event in host_events:
            formatted_event = dict(event)
            if "entry_time" in formatted_event:
                formatted_event["entry_time"] = format_time(formatted_event.get("entry_time"))
            if "statcycletime" in formatted_event:
                formatted_event["statcycletime"] = format_time(formatted_event.get("statcycletime"))
            formatted_events.append(formatted_event)

        filename = os.path.join(
            output_dir,
            f"{safe_filename_part(hostname)}_"
            f"{safe_filename_part(event_type)}_"
            f"{safe_filename_part(time_filename_part)}_"
            f"{timestamp}.json",
        )
        host_data = {
            "data": formatted_events,
            "pageInfo": page_info,
        }

        with open(filename, "w") as outfile:
            json.dump(host_data, outfile, indent=2)

        saved_files.append(filename)
        print(f"\n[INFO] JSON saved: {filename}")

    return saved_files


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


def parse_event_payload(event):
    payload = event.get("event")
    if not payload:
        return None

    if isinstance(payload, dict):
        return payload

    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except ValueError:
            return payload

    return payload


def flatten_payload(value, prefix=""):
    if isinstance(value, dict):
        flattened = []
        for key, item in value.items():
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            flattened.extend(flatten_payload(item, child_prefix))
        return flattened

    if isinstance(value, list):
        if not value:
            return [(prefix, "[]")]
        return [(prefix, json.dumps(value, sort_keys=True))]

    return [(prefix, value)]


def payload_text(event):
    payload = parse_event_payload(event)
    if not payload:
        return ""

    fields = flatten_payload(payload)
    return "; ".join(f"{key}={value}" for key, value in fields if value not in (None, ""))


def extra_field_text(event):
    extra_fields = []
    skip_fields = {
        "entry_time",
        "statcycletime",
        "tenant",
        "deviceuuid",
        "host_name",
        "system_ip",
        "vmanage_system_ip",
        "device_type",
        "eventname",
        "component",
        "severity_level",
        "event",
        "details",
        "id",
    }
    for key, value in event.items():
        if key not in skip_fields and value not in (None, ""):
            extra_fields.append(f"{key}={value}")

    return "; ".join(extra_fields)


def summary_detail_text(event):
    details = event.get("details")
    if details:
        return str(details)

    return extra_field_text(event) or "N/A"


def print_events(data, raw=False):
    events = data.get("data", [])
    page_info = data.get("pageInfo", {})

    print(f"\n[INFO] Retrieved {len(events)} event(s)")
    if page_info.get("totalCount") is not None:
        print(f"[INFO] Total matching events: {page_info.get('totalCount')}")

    if not events:
        return

    header = f"{'Time':19} {'System-IP':15} {'Host':24} {'Severity':10} {'Event':34}"
    print("\n" + header)
    print("-" * 110)

    for event in events:
        print(
            f"{format_time(event.get('entry_time')):19} "
            f"{event.get('system_ip', 'N/A'):15} "
            f"{event.get('host_name', 'N/A'):24} "
            f"{event.get('severity_level', 'N/A'):10} "
            f"{event.get('eventname', 'N/A'):34}"
        )
        print(f"  Details: {summary_detail_text(event)}")
        payload = payload_text(event)
        if payload:
            print(f"  Payload: {payload}")
        extras = extra_field_text(event)
        if extras:
            print(f"  Extra: {extras}")
        if raw:
            print("  Raw:")
            print(json.dumps(event, indent=2, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description="Fetch vManage events by system IP and event type")
    parser.add_argument("-p", "--project", default="dos", help="Project name (default: dos)")
    parser.add_argument("--hours", type=int, default=24, help="Look back this many hours (default: 24)")
    parser.add_argument(
        "--minutes",
        "--mintues",
        dest="minutes",
        type=int,
        help="Look back this many minutes; overrides --hours",
    )
    parser.add_argument("--page-size", type=int, default=100, help="Events to request (default: 100)")
    parser.add_argument(
        "--all-event-types",
        action="store_true",
        help="Print the full vManage event-type reference before the custom menu",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Print the full raw JSON for each returned event",
    )
    parser.add_argument(
        "--out",
        action="store_true",
        help="Save JSON per host to output/hostname_event_type_xhrs_timestamp.json or output/hostname_event_type_xmins_timestamp.json",
    )
    args = parser.parse_args()

    if args.hours <= 0:
        print("[ERROR] --hours must be greater than 0.")
        return
    if args.minutes is not None and args.minutes <= 0:
        print("[ERROR] --minutes must be greater than 0.")
        return
    if args.page_size <= 0:
        print("[ERROR] --page-size must be greater than 0.")
        return
    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    try:
        session, _ = authenticate(config)
        system_ips = prompt_system_ips()
        event_types = []
        if args.all_event_types:
            event_types = get_event_types(session, config["vmanage_host"])
        event_type = choose_event_type(event_types, show_all_reference=args.all_event_types)
        if args.minutes is not None:
            time_operator = "last_n_minutes"
            time_value = args.minutes
            time_label = f"last {args.minutes} minute(s)"
            time_filename_part = f"{args.minutes}mins"
        else:
            time_operator = "last_n_hours"
            time_value = args.hours
            time_label = f"last {args.hours} hour(s)"
            time_filename_part = f"{args.hours}hrs"

        print(
            f"\n[INFO] Fetching {event_type} events for "
            f"{', '.join(system_ips)} from {time_label}"
        )
        data = get_events(
            session,
            config["vmanage_host"],
            system_ips,
            event_type,
            time_operator,
            time_value,
            args.page_size,
        )
        if args.out:
            save_event_json(data, event_type, time_filename_part)
        print_events(data, raw=args.raw)
    except Exception as e:
        print(f"[ERROR] {e}")


if __name__ == "__main__":
    main()
