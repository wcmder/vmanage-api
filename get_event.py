import argparse
import json
from datetime import datetime

from conf import PROJECT_CONFIG
from sdwan_api import authenticate, api_get_with_backoff


CUSTOM_EVENT_TABLE = [
    {
        "event": "fib-update",
        "component": "VPN",
        "description": "FIB route update change",
    },
    {
        "event": "fib-updates",
        "component": "VPN",
        "description": "FIB route updates",
    },
    {
        "event": "route-install-fail",
        "component": "VPN",
        "description": "Route install failure",
    },
]


FIB_EVENT_NAMES = {"fib-update", "fib-updates"}


def prompt_required(prompt):
    while True:
        value = input(prompt).strip()
        if value:
            return value
        print("[WARN] This value is required.")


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
        if available_event_types and event["event"] not in available_event_types:
            status = " [not in vManage event list]"
        print(
            f"{idx} - {event['event']} "
            f"({event['component']}) - {event['description']}{status}"
        )

    while True:
        choice = input("\nEnter number or event-type: ").strip()
        if not choice:
            print("[WARN] Event-type is required.")
            continue

        if choice.isdigit():
            selected_index = int(choice) - 1
            if 0 <= selected_index < len(custom_events):
                return custom_events[selected_index]["event"]

        custom_event_names = {event["event"] for event in custom_events}
        if choice in custom_event_names:
            return choice

        print("[WARN] Invalid event-type selection.")


def build_event_query(system_ip, event_type, hours, page_size):
    return {
        "query": {
            "condition": "AND",
            "rules": [
                {
                    "field": "entry_time",
                    "operator": "last_n_hours",
                    "type": "date",
                    "value": [str(hours)],
                },
                {
                    "field": "system_ip",
                    "operator": "in",
                    "type": "string",
                    "value": [system_ip],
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


def get_events(session, vmanage_host, system_ip, event_type, hours, page_size):
    url = f"{vmanage_host.rstrip('/')}/dataservice/event/page"
    payload = build_event_query(system_ip, event_type, hours, page_size)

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


def get_current_fib(session, vmanage_host, system_ip, vpn_id=None, prefix=None, address_family="IPv4"):
    url = f"{vmanage_host.rstrip('/')}/dataservice/device/ip/fib"
    params = {
        "deviceId": system_ip,
        "address-family": address_family,
    }
    if vpn_id:
        params["vpn-id"] = vpn_id
    if prefix:
        params["prefix"] = prefix

    try:
        resp = session.get(
            url,
            params=params,
            verify=False,
            timeout=90,
            allow_redirects=False,
        )
    except Exception as e:
        raise Exception(f"Request error while fetching current FIB: {e}")

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch current FIB. HTTP {resp.status_code}: {resp.text}")

    try:
        return resp.json().get("data", [])
    except ValueError:
        raise Exception(f"Invalid JSON while fetching current FIB: {resp.text[:500]}")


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


def payload_value(event, wanted_key):
    payload = parse_event_payload(event)
    if not payload:
        return None

    for key, value in flatten_payload(payload):
        if key.split(".")[-1] == wanted_key and value not in (None, ""):
            return str(value)

    return None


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
        if event.get("eventname") in FIB_EVENT_NAMES and not payload_value(event, "prefix"):
            print("  Note: FIB event does not include route prefix/change details; it only reports update time.")
        if raw:
            print("  Raw:")
            print(json.dumps(event, indent=2, sort_keys=True))


def print_current_fib(routes, limit):
    print(f"\n[INFO] Current FIB entries returned: {len(routes)}")
    if not routes:
        return

    header = (
        f"{'VPN':7} {'Prefix':22} {'Next-Hop':16} {'Interface':16} "
        f"{'TLOC':15} {'Color':16} {'Updated':19}"
    )
    print("\n" + header)
    print("-" * 120)

    for route in routes[:limit]:
        print(
            f"{str(route.get('vpn-id', 'N/A')):7} "
            f"{str(route.get('prefix', 'N/A')):22} "
            f"{str(route.get('nexthop-address', route.get('nexthop-addr', 'N/A'))):16} "
            f"{str(route.get('out-ifname', route.get('nexthop-ifname', 'N/A'))):16} "
            f"{str(route.get('ip', route.get('tloc', 'N/A'))):15} "
            f"{str(route.get('color', 'N/A')):16} "
            f"{format_time(route.get('lastupdated')):19}"
        )

    if len(routes) > limit:
        print(f"\n[INFO] Showing {limit} of {len(routes)} current FIB entries.")


def infer_vpn_id(events):
    for event in events:
        vpn_id = payload_value(event, "vrf-name") or payload_value(event, "vpn-id")
        if vpn_id:
            return vpn_id
    return None


def main():
    parser = argparse.ArgumentParser(description="Fetch vManage events by system IP and event type")
    parser.add_argument("-p", "--project", default="dos", help="Project name (default: dos)")
    parser.add_argument("--hours", type=int, default=24, help="Look back this many hours (default: 24)")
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
        "--current-fib",
        action="store_true",
        help="After FIB events, fetch the current FIB table for the selected device",
    )
    parser.add_argument("--vpn-id", help="VPN/VRF ID for --current-fib")
    parser.add_argument("--prefix", help="Prefix filter for --current-fib")
    parser.add_argument(
        "--fib-limit",
        type=int,
        default=50,
        help="Maximum current FIB rows to print (default: 50)",
    )
    args = parser.parse_args()

    if args.hours <= 0:
        print("[ERROR] --hours must be greater than 0.")
        return
    if args.page_size <= 0:
        print("[ERROR] --page-size must be greater than 0.")
        return
    if args.fib_limit <= 0:
        print("[ERROR] --fib-limit must be greater than 0.")
        return

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    try:
        session, _ = authenticate(config)
        system_ip = prompt_required("\nEnter system_ip: ")
        event_types = []
        if args.all_event_types:
            event_types = get_event_types(session, config["vmanage_host"])
        event_type = choose_event_type(event_types, show_all_reference=args.all_event_types)

        print(f"\n[INFO] Fetching {event_type} events for {system_ip} from last {args.hours} hour(s)")
        data = get_events(
            session,
            config["vmanage_host"],
            system_ip,
            event_type,
            args.hours,
            args.page_size,
        )
        print_events(data, raw=args.raw)

        if args.current_fib:
            events = data.get("data", [])
            vpn_id = args.vpn_id or infer_vpn_id(events)
            if vpn_id:
                print(f"\n[INFO] Fetching current FIB for {system_ip}, vpn-id {vpn_id}")
            else:
                print(f"\n[INFO] Fetching current FIB for {system_ip}")

            routes = get_current_fib(
                session,
                config["vmanage_host"],
                system_ip,
                vpn_id=vpn_id,
                prefix=args.prefix,
            )
            print_current_fib(routes, args.fib_limit)
    except Exception as e:
        print(f"[ERROR] {e}")


if __name__ == "__main__":
    main()
