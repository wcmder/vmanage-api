import argparse
import json
import time

from conf import DEFAULT_PROJECT, PROJECT_CONFIG
from sdwan_api import authenticate, api_get_with_backoff


SPEED_STOP_ENDPOINT = "/dataservice/stream/device/speed/stop/{session_id}"
SPEED_DISABLE_ENDPOINT = "/dataservice/stream/device/speed/disable/{session_id}"
SPEED_RESULT_ENDPOINT = "/dataservice/stream/device/speed/{session_id}"
POST_ACTION_WAIT_SECONDS = 5


def format_api_error(prefix, resp):
    try:
        payload = resp.json()
    except ValueError:
        snippet = resp.text[:500] or resp.reason or "(empty response body)"
        return f"{prefix}. HTTP {resp.status_code}. {snippet}"

    error_info = payload.get("error")
    if isinstance(error_info, dict):
        message = error_info.get("message", "API error")
        code = error_info.get("code", "UNKNOWN")
        details = error_info.get("details", "")
        type_name = error_info.get("type", "")

        parts = [f"{prefix}. HTTP {resp.status_code}.", f"{message} [{code}]"]
        if details:
            parts.append(details)
        if type_name and type_name != "error":
            parts.append(f"type={type_name}")
        return " ".join(parts)

    return f"{prefix}. HTTP {resp.status_code}. {json.dumps(payload)[:500]}"


def stop_speed_test_session(session, vmanage_host, session_id):
    url = f"{vmanage_host.rstrip('/')}{SPEED_STOP_ENDPOINT.format(session_id=session_id)}"
    resp = api_get_with_backoff(session, url, timeout=90)

    if resp is None:
        raise Exception(f"Failed to stop speed test session {session_id}.")

    if resp.status_code != 200:
        raise Exception(format_api_error(f"Failed to stop speed test session {session_id}", resp))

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
        raise Exception(format_api_error(f"Failed to disable speed test session {session_id}", resp))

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
        raise Exception(format_api_error(f"Failed to fetch speed test result for session {session_id}", resp))

    try:
        return resp.json()
    except ValueError:
        return {"raw_text": resp.text}


def extract_speed_test_status(result_info):
    if isinstance(result_info, dict):
        data = result_info.get("data")
        if isinstance(data, dict):
            return str(data.get("status", "unknown")).strip().lower()
        if isinstance(data, list) and data:
            last_entry = data[-1]
            if isinstance(last_entry, dict):
                return str(last_entry.get("status", "unknown")).strip().lower()
        if isinstance(data, list) and not data:
            return "pending_data"
        top_level_status = result_info.get("status")
        if top_level_status not in (None, ""):
            return str(top_level_status).strip().lower()
    return "unknown"


def main():
    parser = argparse.ArgumentParser(description="Stop an SD-WAN speed test session")
    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)",
    )
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")

    session, _devices = authenticate(config)

    session_id = input("Enter the speed test session ID to stop: ").strip()
    if not session_id:
        print("[ERROR] Session ID is required.")
        return

    try:
        result_before = get_speed_test_result(session, config["vmanage_host"], session_id)
        status_before = extract_speed_test_status(result_before)
        print(f"[INFO] Current result for sessionId={session_id}: status={status_before}")
        print(f"[INFO] Current result for sessionId={session_id}")
        print(json.dumps(result_before, indent=2))
    except Exception as exc:
        print(f"[WARN] Unable to fetch current session state before stop: {exc}")

    try:
        result = stop_speed_test_session(session, config["vmanage_host"], session_id)
    except Exception as exc:
        print(f"[ERROR] {exc}")
        return

    if result.get("status") == "fail" and "different owner" in str(result.get("message", "")).lower():
        print("[WARN] Stop failed because the session belongs to a different owner. Trying disable...")
        try:
            result = disable_speed_test_session(session, config["vmanage_host"], session_id)
            print(
                f"[INFO] Disable request sent for sessionId={session_id}: "
                f"status={extract_speed_test_status(result)}"
            )
        except Exception as exc:
            print(f"[ERROR] {exc}")
            return
    else:
        print(
            f"[INFO] Stop request sent for sessionId={session_id}: "
            f"status={extract_speed_test_status(result)}"
        )

    try:
        time.sleep(POST_ACTION_WAIT_SECONDS)
        result_after = get_speed_test_result(session, config["vmanage_host"], session_id)
        status_after = extract_speed_test_status(result_after)
        print(f"[INFO] Updated result for sessionId={session_id}: status={status_after}")
        print(f"[INFO] Updated result for sessionId={session_id}")
        print(json.dumps(result_after, indent=2))
    except Exception as exc:
        print(f"[WARN] Unable to fetch updated session state after stop/disable: {exc}")


if __name__ == "__main__":
    main()
