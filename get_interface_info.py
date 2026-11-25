#!/usr/bin/env python3
"""
vManage interface matcher (compatible with api_get_with_backoff returning requests.Response)

Per your API guide:
- deviceId parameter for /dataservice/device/interface is the Device IP (system-ip),
  e.g. deviceId=169.254.10.10

Features:
- Prompt: scan ALL devices or only a comma-separated list of system IPs
- Prompt: optional interface filters (if-oper-status, duplex, auto-neg, speed-mbps)
- Fetch interfaces per device
- Match interfaces
- Pretty aligned console output (wide columns + truncation)
- Save ONE FILE PER HOST:
    output/reports/<hostname>_if_info_<YYYYMMDD_HHMM>.txt
"""

import argparse
from output_paths import add_output_argument
import csv
import ipaddress
import json
import os
import re
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Tuple, Optional, Set
from urllib.parse import quote_plus

from sdwan_api import authenticate, api_get_with_backoff, prompt_for_system_ip_filter
from conf import DEFAULT_PROJECT, PROJECT_CONFIG



BLUE = "\033[34m"
GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"


# =====================================================================
#  USER-PROMPTED FILTERS (API GUIDE KEYS)
# =====================================================================
FILTER_FIELDS = {
    "vpn-id": {"prompt": "vpn-id(s) comma-separated (e.g. 0,1,512)"},
    "ifname": {"prompt": "interface name(s) comma-separated (exact unless -r)"},
    "ip-address": {"prompt": "ip address assgined (yes/no)"},
    "if-oper-status": {"prompt": "if-oper-status (up/down)"},
    "auto-negotiate": {"prompt": "auto-negotiate (true/false)"},
    "negotiated-duplex-mode": {"prompt": "negotiated duplex mode (full/half)"},
    "speed-mbps": {"prompt": "speed (e.g. 1000, 10000)"},
}

# Display fields (API guide keys) — widened for readability
DISPLAY_FIELDS: List[Tuple[str, str, int]] = [
    ("ifname", "IfName", 30),
    ("ip-address", "IP", 20),
    ("ipv4-subnet-mask", "SubnetMask", 18),
    ("hwaddr", "MAC", 22),
]

PORT_STATUS_DISPLAY_FIELDS: List[Tuple[str, str, int]] = [
    ("if-oper-status", "Oper", 30),
    ("if-admin-status", "Admin", 16),
    ("auto-negotiate", "AutoNeg", 10),
    ("negotiated-duplex-mode", "NegDuplex", 12),
    ("negotiated-port-speed", "NegSpeed", 12),
    ("speed-mbps", "SpeedMbps", 10),
]

TRAILING_DISPLAY_FIELDS: List[Tuple[str, str, int]] = [
    ("vpn-id", "VPN", 5),
]

SECURITY_DISPLAY_FIELDS: List[Tuple[str, str, int]] = [
    ("encap", "Encap", 8),
    ("tloc-public-ip", "TLOC-Public-IP", 20),
    ("color", "Color", 18),
    ("negotiated-encryption-algo", "NegotiatedEncrypt", 24),
]

TLOC_INTERFACE_FIELDS = (
    "encap",
    "tloc-public-ip",
    "color",
)

# Base columns (left side)
HOST_W = 28
SYSIP_W = 15


# =====================================================================
#  HELPERS
# =====================================================================
def _normalize(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip().lower()


def _safe_filename(name: str) -> str:
    name = (name or "").strip()
    name = name.replace("/", "_").replace("\\", "_")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    return name or "unknown_host"


def fmt(val: Any, width: int) -> str:
    """
    Format table fields nicely:
      - Convert None/empty -> n/a
      - Truncate long strings with ...
      - Pad to fixed width
    """
    s = "n/a" if val is None else str(val)
    if s == "":
        s = "n/a"
    if len(s) > width:
        if width <= 3:
            return s[:width]
        return s[: width - 3] + "..."
    return f"{s:{width}}"

def _split_csv_list(s: str) -> List[str]:
    return [x.strip() for x in s.split(",") if x.strip()]

def prompt_for_filters() -> Dict[str, Any]:
    user_filters: Dict[str, Any] = {}

    print("\nInterface Match Filters (leave blank to skip)\n---------------------------------------------")
    for field, meta in FILTER_FIELDS.items():
        val = input(f"{meta['prompt']}: ").strip()
        if not val:
            continue

        # multi-value fields
        if field in ("vpn-id", "ifname"):
            user_filters[field] = [_normalize(x) for x in _split_csv_list(val)]
        else:
            user_filters[field] = _normalize(val)

    if not user_filters:
        print("\n[INFO] No filters selected → matching ALL interfaces\n")
    else:
        # nicer print
        parts = []
        for k, v in user_filters.items():
            if isinstance(v, list):
                parts.append(f"{k}=[{', '.join(v)}]")
            else:
                parts.append(f"{k}={v}")
        print(f"\n[INFO] Using filters: {', '.join(parts)}\n")

    return user_filters


def normalize_duplex_expected(expected: str) -> str:
    """
    User enters: full / half / full-duplex / half-duplex
    Normalize into the device-returned form:
        full-duplex / half-duplex
    """
    e = expected.strip().lower()
    if e in ("full", "full-duplex"):
        return "full-duplex"
    if e in ("half", "half-duplex"):
        return "half-duplex"
    return e


def parse_cidr(value: str) -> str:
    """Validate a CIDR and normalize host bits to its network address."""
    if "/" not in value:
        raise argparse.ArgumentTypeError("CIDR must include a prefix length, e.g. 10.0.0.0/8")
    try:
        return str(ipaddress.ip_network(value, strict=False))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid CIDR: {value}") from exc


def interface_matches(iface: Dict[str, Any], user_filters: Dict[str, Any], relax: bool) -> bool:
    """
    This is to filter all interfaces based on uesr input -

    Special rule:
      - if-oper-status:
          * user enters 'up'   => match if-oper-status containing 'ready' or 'up'
          * user enters 'down' => match if-oper-status NOT containing 'ready'
          * otherwise          => normal substring match

    Other fields:
      - true/false => exact match
      - otherwise  => substring match

    Duplex rule:
      - negotiated-duplex-mode:
          * user enters full/half → match full-duplex/half-duplex exactly
    """

    for field, expected in user_filters.items():
        if field == "cidr":
            try:
                address = ipaddress.ip_interface(str(iface.get("ip-address", "")).strip()).ip
                network = ipaddress.ip_network(expected, strict=False)
            except ValueError:
                return False
            if address.is_unspecified or address not in network:
                return False
            continue

        actual = _normalize(iface.get(field, ""))

        if actual == "":
            return False

        # ------------------------------------------------------
        # SPECIAL CASE: ifname (allow multiple; case-insensitive)
        #   - exact match by default
        #   - substring match if relax=True
        #   - OR logic across the list
        # ------------------------------------------------------
        if field == "ifname":
            have = _normalize(iface.get("ifname", ""))
            wants = expected if isinstance(expected, list) else [_normalize(expected)]

            if relax:
                if not any(w in have for w in wants):
                    return False
            else:
                if have not in wants:
                    return False
            continue
        
        # ------------------------------------------------------
        # SPECIAL CASE: vpn-id (allow multiple; exact match)
        # ------------------------------------------------------
        if field == "vpn-id":
            have = _normalize(iface.get("vpn-id", ""))
            wants = expected if isinstance(expected, list) else [_normalize(expected)]
            # normalize user entries like "vpn 0"
            wants = [w.replace("vpn", "").strip() for w in wants]
            if have not in wants:
                return False
            continue


        # ------------------------------------------------------
        # SPECIAL CASE: if-oper-status up/down csvcut
        # ------------------------------------------------------
        if field == "if-oper-status":
            if expected == "up":
                # Treat "ready" as operational UP
                if not any(word in actual for word in ("ready", "up")):
                    return False

            elif expected == "down":
                # Down = anything NOT ready
                if any(word in actual for word in ("ready", "up")):
                    return False

            else:
                # Normal substring match
                if expected not in actual:
                    return False

            continue

        # ------------------------------------------------------
        # SPECIAL CASE: Duplex normalization
        # full → full-duplex, half → half-duplex
        # ------------------------------------------------------
        if field == "negotiated-duplex-mode":
            want = normalize_duplex_expected(expected)

            # Exact match is safest
            if actual != want:
                return False

            continue

        # ------------------------------------------------------
        # SPECIAL CASE: ip-address
        # yes - interface has IP address
        # no - interface has 0.0.0.0 or '' or - or None or n/a
        # ------------------------------------------------------
        if field == "ip-address":
            have = _normalize(iface.get("ip-address", ""))

            # match interface with IP address
            if _normalize(expected) == "yes":
                if have in ("0.0.0.0", "", "-", "None", "n/a"):
                    return False
            if _normalize(expected) == "no":
                if have not in ("0.0.0.0", "", "-", "None", "n/a"):
                    return False
            
            continue

        # ------------------------------------------------------
        # BOOLEAN exact match
        # ------------------------------------------------------
        if expected in ("true", "false"):
            if actual != expected:
                return False

            continue

        # ------------------------------------------------------
        # Normal substring match
        # ------------------------------------------------------
        if expected not in actual:
            return False

    return True


def build_header(display_fields: List[Tuple[str, str, int]]) -> str:
    row = f"{'Hostname':{HOST_W}} {'System-IP':{SYSIP_W}} "
    for _key, label, width in display_fields:
        row += f"{label:{width}} "
    return row.rstrip()


def pretty_field(key: str, val: Any) -> Any:
    if val is None:
        return None

    s = str(val).strip()

    # Always normalize these two keys
    if key == "negotiated-port-speed":
        # speed-1gb -> 1gb, speed-100mb -> 100mb
        if s.lower().startswith("speed-"):
            return s[6:]  # remove "speed-"
        return s

    if key == "negotiated-duplex-mode":
        # full-duplex/half-duplex/auto-duplex/unknown-duplex -> full/half/auto/unknown
        return s.replace("-duplex", "").replace("-Duplex", "").replace("-DUPLEX", "")

    return s


def is_public_ip(value: Any) -> bool:
    """Return True for a globally routable IP, accepting optional CIDR notation."""
    try:
        return ipaddress.ip_interface(str(value).strip()).ip.is_global
    except ValueError:
        return False


def subnet_mask_from_cidr(value: Any) -> str:
    """Return the dotted IPv4 mask from a CIDR address, or an empty string."""
    try:
        interface = ipaddress.ip_interface(str(value).strip())
    except ValueError:
        return ""
    if interface.version != 4 or "/" not in str(value):
        return ""
    return str(interface.netmask)


def interface_lookup_key(system_ip: Any, vpn_id: Any, ifname: Any) -> Tuple[str, str, str]:
    """Build a normalized key shared by live and CEdge interface records."""
    return (
        _normalize(system_ip),
        _normalize(vpn_id),
        _normalize(ifname),
    )


def normalize_ip(value: Any) -> str:
    """Normalize an IPv4/IPv6 value while discarding optional CIDR notation."""
    text = str(value or "").strip()
    try:
        return str(ipaddress.ip_interface(text).ip)
    except ValueError:
        return text.lower()


def is_controller_device(device: Dict[str, Any]) -> bool:
    """Identify SD-WAN controllers from common inventory role fields."""
    role_values = {
        _normalize(device.get(field))
        for field in ("device-type", "deviceType", "personality", "device-role", "deviceRole")
    }
    controller_names = {
        "vmanage",
        "manager",
        "sdwan-manager",
        "vsmart",
        "vbond",
        "validator",
        "controller",
    }
    return any(
        role in controller_names
        or any(name in role for name in ("vmanage", "sdwan-manager", "vsmart", "vbond", "validator"))
        for role in role_values
        if role
    )


def build_row(
    hostname: str,
    system_ip: str,
    iface: Dict[str, Any],
    display_fields: List[Tuple[str, str, int]],
) -> str:
    row = f"{fmt(hostname, HOST_W)} {fmt(system_ip, SYSIP_W)} "
    for key, _label, width in display_fields:
        raw = iface.get(key)
        v = pretty_field(key, raw)
        row += fmt(v, width) + " "

    return row.rstrip()


def build_full_interface_url(vmanage_host: str, device_ip: str) -> str:
    """
    Per your guide: deviceId = Device IP (system-ip)
    """
    base = (vmanage_host or "").rstrip("/")
    return f"{base}/dataservice/device/interface?deviceId={device_ip}"


def parse_response_json(resp, url: str, debug_once: bool = False) -> Optional[Dict[str, Any]]:
    """
    api_get_with_backoff returns a requests.Response object.
    Convert to JSON dict via resp.json().
    If response is redirect/HTML/non-JSON, print a short warning (once).
    """
    if resp is None:
        return None

    status = getattr(resp, "status_code", None)

    if status in (301, 302, 303, 307, 308):
        if debug_once:
            loc = ""
            try:
                loc = resp.headers.get("Location", "")
            except Exception:
                pass
            print(f"[WARN] Redirect for {url} status={status} location={loc}\n")
        return None

    try:
        return resp.json()
    except Exception:
        if debug_once:
            ct = ""
            try:
                ct = resp.headers.get("Content-Type", "")
            except Exception:
                pass
            body = ""
            try:
                body = (resp.text or "")[:400]
            except Exception:
                body = str(resp)[:400]
            print(f"[WARN] Non-JSON response for {url} status={status} content-type={ct}")
            print(f"[WARN] Body (first 400 chars): {body}\n")
        return None


def fetch_cedge_subnet_masks(session, vmanage_host: str) -> Dict[Tuple[str, str, str], str]:
    """Load all CEdge interface masks, following the state API pagination."""
    base_url = f"{vmanage_host.rstrip('/')}/dataservice/data/device/state/CEdgeInterface"
    masks: Dict[Tuple[str, str, str], str] = {}
    start_id: Optional[str] = None
    seen_start_ids: Set[str] = set()

    while True:
        url = f"{base_url}?count=1000"
        if start_id is not None:
            url += f"&startId={quote_plus(start_id)}"

        response = api_get_with_backoff(session, url)
        payload = parse_response_json(response, url)
        if payload is None or not isinstance(payload.get("data"), list):
            status = getattr(response, "status_code", "n/a") if response is not None else "n/a"
            print(f"[WARN] Could not load CEdge subnet masks (status={status}).")
            break

        for record in payload["data"]:
            mask = str(record.get("ipv4-subnet-mask") or "").strip()
            if not mask or mask in {"-", "n/a"}:
                continue
            key = interface_lookup_key(
                record.get("vmanage-system-ip") or record.get("vdevice-name"),
                record.get("vpn-id"),
                record.get("ifname"),
            )
            if all(key):
                masks[key] = mask

        page_info = payload.get("pageInfo") or {}
        if not page_info.get("moreEntries"):
            break

        next_start_id = str(page_info.get("endId") or "").strip()
        if not next_start_id or next_start_id in seen_start_ids:
            print("[WARN] CEdge subnet-mask pagination stopped due to a missing/repeated endId.")
            break
        seen_start_ids.add(next_start_id)
        start_id = next_start_id

    return masks


def fetch_advertised_tlocs(
    session,
    vmanage_host: str,
    device_ip: str,
) -> Dict[str, Dict[str, Any]]:
    """Return advertised TLOC properties keyed by the transport's private IP."""
    url = (
        f"{vmanage_host.rstrip('/')}/dataservice/device/omp/tlocs/advertised"
        f"?deviceId={quote_plus(device_ip)}"
    )
    response = api_get_with_backoff(session, url)
    payload = parse_response_json(response, url)
    if payload is None or not isinstance(payload.get("data"), list):
        status = getattr(response, "status_code", "n/a") if response is not None else "n/a"
        print(f"[WARN] Could not load advertised TLOCs for {device_ip} (status={status}).")
        return {}

    by_private_ip: Dict[str, Dict[str, Any]] = {}
    for record in payload["data"]:
        private_ip = normalize_ip(record.get("tloc-private-ip"))
        if private_ip and private_ip not in {"-", "n/a"}:
            by_private_ip.setdefault(private_ip, record)
    return by_private_ip


def fetch_inbound_encryption_algorithms(
    session,
    vmanage_host: str,
    device_ip: str,
) -> Dict[str, Set[str]]:
    """Index unique inbound algorithms by local color and destination IP."""
    url = (
        f"{vmanage_host.rstrip('/')}/dataservice/device/ipsec/inbound"
        f"?deviceId={quote_plus(device_ip)}"
    )
    response = api_get_with_backoff(session, url)
    payload = parse_response_json(response, url)
    if payload is None or not isinstance(payload.get("data"), list):
        status = getattr(response, "status_code", "n/a") if response is not None else "n/a"
        print(f"[WARN] Could not load inbound IPsec data for {device_ip} (status={status}).")
        return {}

    records = payload["data"]
    if not records:
        print(f"[INFO] No active inbound IPsec tunnels returned for {device_ip}.")
        return {}

    algorithm_fields = (
        "negotiated-encryption-algo",
        "negotiated-encryption-algorithm",
        "encryption-algo",
        "encryption-algorithm",
        "cipher-suite",
    )
    by_tloc: Dict[str, Set[str]] = {}
    for record in records:
        color = _normalize(record.get("local-tloc-color"))
        destination_ip = normalize_ip(record.get("dest-ip"))
        algorithm = ""
        for field in algorithm_fields:
            candidate = str(record.get(field) or "").strip()
            if candidate:
                algorithm = candidate
                break
        if not algorithm or algorithm in {"-", "n/a"}:
            continue
        if color:
            by_tloc.setdefault(f"color:{color}", set()).add(algorithm)
        if destination_ip and destination_ip not in {"-", "n/a"}:
            by_tloc.setdefault(f"ip:{destination_ip}", set()).add(algorithm)

    if not by_tloc:
        relevant_keys = sorted(
            {
                str(key)
                for record in records
                for key in record
                if any(word in str(key).lower() for word in ("encrypt", "cipher", "algo"))
            }
        )
        key_summary = ", ".join(relevant_keys) if relevant_keys else "none"
        print(
            f"[WARN] {len(records)} inbound IPsec row(s) returned for {device_ip}, "
            f"but no encryption algorithm was found. Related fields: {key_summary}"
        )
    return by_tloc


def format_unique_set(values: Set[str]) -> str:
    """Format unique values deterministically using set-style braces."""
    return "{" + ", ".join(sorted(values, key=str.lower)) + "}" if values else ""


def print_summary(
    *,
    total_matches: int,
    dev_scanned: int,
    dev_failed: int,
    iface_seen: int,
    user_filters: Dict[str, Any],
) -> None:
    
    ok = dev_scanned - dev_failed

    print("\n[INFO] Summary:")
    print(f"  Total matches: {total_matches}")
    print(f"  Devices successful scanned: {ok} out of {dev_scanned}")
    print(f"  Devices scan failed: {dev_failed}")
    print(f"  Interfaces returned (total): {iface_seen}")

    if iface_seen == 0:
        print("  TIP: If Interfaces returned is 0, check WARN output above or enable printed_debug.")

    print("  Filters used:")
    if not user_filters:
        print("    None")
    else:
        for k, v in user_filters.items():
            if isinstance(v, list):
                print(f"    {k} = {', '.join(v)}")
            else:
                print(f"    {k} = {v}")

    print("")

def save_matches_csv(
    matches: List[Dict[str, Any]],
    output_dir: Path,
    timestamp: str,
    display_fields: List[Tuple[str, str, int]],
) -> Path:
    """
    Save all matches to ONE CSV file.
    Columns: hostname, system_ip, plus all DISPLAY_FIELDS keys.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = output_dir / f"sdr_if_info_{timestamp}.csv"

    field_keys = [k for (k, _label, _w) in display_fields]
    header = ["hostname", "system_ip"] + field_keys

    with open(filename, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)

        for m in matches:
            iface = m["iface"]
            row = [m["hostname"], m["system_ip"]]
            for k in field_keys:
                raw = iface.get(k, "")
                pretty = pretty_field(k, raw)
                row.append("" if pretty is None else str(pretty))
            w.writerow(row)

    return filename


def save_matches_excel(
    matches: List[Dict[str, Any]],
    output_dir: Path,
    timestamp: str,
    display_fields: List[Tuple[str, str, int]],
) -> Path:
    """Save matches to Excel and display globally routable IP addresses in red."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError as exc:
        raise RuntimeError(
            "Excel output requires openpyxl. Run: python -m pip install -r requirements.txt"
        ) from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    filename = output_dir / f"sdr_if_info_{timestamp}.xlsx"
    field_keys = [key for key, _label, _width in display_fields]
    header = ["hostname", "system_ip"] + field_keys
    ip_column = header.index("ip-address") + 1

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Interface Info"
    sheet.append(header)
    sheet.freeze_panes = "A2"

    for cell in sheet[1]:
        cell.font = Font(bold=True)

    for match in matches:
        iface = match["iface"]
        row = [match["hostname"], match["system_ip"]]
        for key in field_keys:
            value = pretty_field(key, iface.get(key, ""))
            row.append("" if value is None else str(value))
        sheet.append(row)

        ip_cell = sheet.cell(row=sheet.max_row, column=ip_column)
        if is_public_ip(ip_cell.value):
            ip_cell.font = Font(color="FFFF0000")

    for column_cells in sheet.columns:
        max_length = max(len(str(cell.value or "")) for cell in column_cells)
        sheet.column_dimensions[column_cells[0].column_letter].width = min(max_length + 2, 50)

    sheet.auto_filter.ref = sheet.dimensions
    workbook.save(filename)
    return filename


def save_error_log(errors: List[str], output_dir: Path, timestamp: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = output_dir / f"errors_if_info_{timestamp}.txt"
    with open(filename, "w", encoding="utf-8") as f:
        if not errors:
            f.write("No errors.\n")
        else:
            for line in errors:
                f.write(line + "\n")
    return filename

# =====================================================================
#  CORE LOGIC
# =====================================================================

def find_matching_interfaces(
    project: str,
    csv: bool = False,
    excel: bool = False,
    relax: bool = False,
    ip: bool = False,
    security_data: bool = False,
    port_status: bool = False,
    out: Path = Path("output") / "reports",
    cidr: Optional[str] = None,
) -> None:
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'.")
        return

    config = PROJECT_CONFIG[project]
    vmanage_host = config.get("vmanage_host", "")
    if not vmanage_host:
        print("[ERROR] PROJECT_CONFIG missing 'vmanage_host' for this project.")
        return

    session, devices = authenticate(config)
    if not devices:
        print("[ERROR] No devices returned from vManage.")
        return

    print(f"\n[INFO] Retrieved {len(devices)} devices from vManage\n")

    filtered_sys_ips = prompt_for_system_ip_filter(devices)
    user_filters = prompt_for_filters()
    if cidr:
        user_filters["cidr"] = parse_cidr(cidr)
        print(f"[INFO] Filtering interface IP addresses within {user_filters['cidr']}")
    display_fields = (
        DISPLAY_FIELDS
        + (PORT_STATUS_DISPLAY_FIELDS if port_status else [])
        + TRAILING_DISPLAY_FIELDS
        + (SECURITY_DISPLAY_FIELDS if security_data else [])
    )

    print("[INFO] Loading CEdge IPv4 subnet masks...")
    cedge_subnet_masks = fetch_cedge_subnet_masks(session, vmanage_host)
    print(f"[INFO] Loaded {len(cedge_subnet_masks)} CEdge subnet mask(s).\n")

    matches: List[Dict[str, Any]] = []

    dev_scanned = 0
    dev_failed = 0
    iface_seen = 0
    printed_debug = False
    error_lines: List[str] = []

    scan_total = sum(
        1 for d in devices
        if (d.get("system-ip") and
            (not filtered_sys_ips or d.get("system-ip").strip() in filtered_sys_ips))
    )
    print(f"\n[INFO] Scanning {scan_total} device(s)...\n")

    for dev in devices:
        hostname = dev.get("host-name", "n/a")
        system_ip = (dev.get("system-ip") or "").strip()

        if filtered_sys_ips and system_ip not in filtered_sys_ips:
            continue
        if not system_ip:
            continue

        dev_scanned += 1
        remaining = scan_total - dev_scanned
        width = len(str(scan_total))

        print(
            f"[INFO]  "
            f"({dev_scanned:{width}d}/{scan_total:{width}d}) "
            f"Remaining: {BLUE}{remaining:{width}d}{RESET}  |  "
            f"{system_ip:15}  |  "
            f"{hostname:25}"
        )

        url = build_full_interface_url(vmanage_host, system_ip)
        resp = api_get_with_backoff(session, url)
        payload = parse_response_json(resp, url, debug_once=(not printed_debug))

        if payload is None:
            dev_failed += 1
            status = getattr(resp, "status_code", "n/a") if resp is not None else "n/a"
            reason = getattr(resp, "reason", "") if resp is not None else ""
            reason_part = f", reason={reason}" if reason else ""
            fail_line = (
                f"[{hostname} ({system_ip})] Failed to fetch/parse interface payload "
                f"(status={status}{reason_part}) url={url}"
            )
            error_lines.append(fail_line)
            printed_debug = True
            continue

        data = payload.get("data")
        if not isinstance(data, list):
            dev_failed += 1
            fail_line = (
                f"[{hostname} ({system_ip})] Unexpected JSON shape from interface endpoint "
                f"(missing/invalid 'data' list) url={url}"
            )
            error_lines.append(fail_line)
            if printed_debug:
                print("[DEBUG] Unexpected JSON shape from interface endpoint.")
                print(f"[DEBUG] URL: {url}")
                print(json.dumps(payload, indent=2, default=str)[:1200], "\n")
                printed_debug = True
            continue

        # DEBUG: Print ALL available interface fields once (toggle style kept)
        if data and printed_debug:
            print("\n[DEBUG] Available keys in interface record:\n")
            keys = sorted(data[0].keys())
            for k in keys:
                print(f"  {k}")
            print("\n[DEBUG] Sample values for each key:\n")
            for k in keys:
                print(f"  {k:25} = {data[0].get(k)}")
            print("\n[DEBUG] End of interface field dump\n")
            printed_debug = False

        iface_seen += len(data)

        has_vpn0_ip = any(
            _normalize(item.get("vpn-id")) == "0"
            and normalize_ip(item.get("ip-address")) not in {"", "-", "0.0.0.0", "n/a"}
            for item in data
        )
        advertised_tlocs: Dict[str, Dict[str, Any]] = {}
        inbound_algorithms: Dict[str, Set[str]] = {}
        if security_data and has_vpn0_ip and not is_controller_device(dev):
            advertised_tlocs = fetch_advertised_tlocs(session, vmanage_host, system_ip)
            inbound_algorithms = fetch_inbound_encryption_algorithms(
                session, vmanage_host, system_ip
            )

        for iface_data in data:
            iface = dict(iface_data)
            mask = cedge_subnet_masks.get(
                interface_lookup_key(system_ip, iface.get("vpn-id"), iface.get("ifname"))
            )
            if not mask:
                mask = subnet_mask_from_cidr(iface.get("ip-address"))
            iface["ipv4-subnet-mask"] = mask

            if security_data and _normalize(iface.get("vpn-id")) == "0":
                tloc = advertised_tlocs.get(normalize_ip(iface.get("ip-address")), {})
                for field in TLOC_INTERFACE_FIELDS:
                    iface[field] = tloc.get(field, "")
                color = _normalize(tloc.get("color"))
                active_algorithms: Set[str] = set()
                if color:
                    active_algorithms.update(inbound_algorithms.get(f"color:{color}", set()))
                for address in (
                    normalize_ip(iface.get("ip-address")),
                    normalize_ip(tloc.get("tloc-public-ip")),
                ):
                    if address:
                        active_algorithms.update(
                            inbound_algorithms.get(f"ip:{address}", set())
                        )
                iface["negotiated-encryption-algo"] = format_unique_set(active_algorithms)

            # ------------------------------------------------------
            # -i / --ip flag → exclude interfaces without real IP
            # ------------------------------------------------------
            if ip:
                ip_val = str(iface.get("ip-address", "")).strip()
                if ip_val in ("0.0.0.0", "", "-", "None", "n/a"):
                    continue

            if interface_matches(iface, user_filters, relax):
                matches.append({
                    "hostname": hostname,
                    "system_ip": system_ip,
                    "iface": iface,
                })

    output_dir = out
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    if error_lines:
        error_path = save_error_log(error_lines, output_dir, timestamp)
        print(f"[INFO] Saved error log: {error_path}")

    if not matches:
        print("\n[INFO] No matching interfaces found.")
        print_summary(
            total_matches=0,
            dev_scanned=dev_scanned,
            dev_failed=dev_failed,
            iface_seen=iface_seen,
            user_filters=user_filters,
        )
        return

    header = build_header(display_fields)
    sep = "-" * max(120, len(header))

    print("\nMatched Interfaces\n------------------")
    print(header)
    print(sep)
    for m in matches:
        print(build_row(m["hostname"], m["system_ip"], m["iface"], display_fields))

    print_summary(
        total_matches=len(matches),
        dev_scanned=dev_scanned,
        dev_failed=dev_failed,
        iface_seen=iface_seen,
        user_filters=user_filters,
    )

    # ===================== Output =====================
    if csv:
        csv_path = save_matches_csv(matches, output_dir, timestamp, display_fields)
        print(f"[INFO] Saved CSV: {csv_path}")
        print("\nDONE!\n")
        return

    if excel:
        try:
            excel_path = save_matches_excel(matches, output_dir, timestamp, display_fields)
        except RuntimeError as exc:
            print(f"[ERROR] {exc}")
            return
        print(f"[INFO] Saved Excel: {excel_path}")
        print("[INFO] Public IP addresses in the ip-address column are shown in red.")
        print("\nDONE!\n")
        return

    # Default: Save one file per host (pretty formatted)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for m in matches:
        grouped.setdefault(m["hostname"], []).append(m)

    output_dir.mkdir(parents=True, exist_ok=True)

    for hostname, items in grouped.items():
        safe_host = _safe_filename(hostname)
        filename = output_dir / f"{safe_host}_if_info_{timestamp}.txt"

        with open(filename, "w", encoding="utf-8") as f:
            f.write(header + "\n")
            f.write(sep + "\n")
            for m in items:
                f.write(
                    build_row(m["hostname"], m["system_ip"], m["iface"], display_fields)
                    + "\n"
                )

            if user_filters:
                f.write("\nFilters: " + ", ".join(f"{k}={v}" for k, v in user_filters.items()) + "\n")
            f.write(f"Total matches for host: {len(items)}\n")

        print(f"[INFO] Saved: {filename}")

    print("\nDONE!\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "vManage interface matcher with per-host TXT, combined CSV, or formatted Excel output"
        )
    )
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument(
        "-c", "--csv",
        action="store_true",
        help="Save ONE combined CSV (no per-host TXT files)"
    )
    output_group.add_argument(
        "-e", "--excel",
        action="store_true",
        help="Save ONE Excel file; public IP addresses are displayed in red"
    )
    parser.add_argument(
        "-r", "--relax",
        action="store_true",
        help="Relax interface name match (substring instead of exact)"
    )
    parser.add_argument(
        "-i", "--ip",
        action="store_true",
        help="Exclude interfaces with IP 0.0.0.0"
    )
    parser.add_argument(
        "--cidr",
        type=parse_cidr,
        help="Only include interface IPs within this IPv4/IPv6 CIDR (e.g. 10.20.0.0/16)"
    )
    parser.add_argument(
        "--security-data",
        action="store_true",
        help="Include VPN 0 TLOC and unique inbound IPsec encryption data"
    )
    parser.add_argument(
        "--port-status",
        action="store_true",
        help="Include interface status, negotiation, duplex, and speed columns"
    )
    
    add_output_argument(parser, default_folder="reports")
    args = parser.parse_args()

    find_matching_interfaces(
        args.project.lower().strip(),
        csv=args.csv,
        excel=args.excel,
        relax=args.relax,
        ip=args.ip,
        security_data=args.security_data,
        port_status=args.port_status,
        out=args.out,
        cidr=args.cidr,
    )


if __name__ == "__main__":
    main()
