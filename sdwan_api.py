import requests
from auth_cache import AuthCache
import urllib3
import base64
import binascii
import getpass
import keyring
import time
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

def _looks_like_html(resp) -> bool:
    ct = (resp.headers.get("Content-Type") or "").lower()
    if "text/html" in ct:
        return True
    head = (resp.text or "")[:200].lower()
    return "<html" in head or "<!doctype html" in head


def api_get_with_backoff(session, url, max_retries=5, backoff_factor=1.0, timeout=60):
    """
    Returns a Response object except on connection-level exceptions.
    Retries on 429 and retries once after session reauthentication on 401.
    Final 429/401 Response is returned when recovery is unsuccessful.
    """
    delay = backoff_factor
    last_resp = None
    reauth_attempted = False

    for attempt in range(max_retries):
        try:
            resp = session.get(
                url,
                verify=False,
                timeout=timeout,
                allow_redirects=False,   # important for vManage auth redirects
            )
            last_resp = resp
        except Exception as e:
            print(f"[WARN] Request error for {url}: {e}")
            return None

        if resp.status_code == 401 and not reauth_attempted:
            reauthenticate = getattr(session, "_sdwan_reauthenticate", None)
            if callable(reauthenticate):
                reauth_attempted = True
                print(f"[WARN] 401 Unauthorized for {url}; refreshing authentication.")
                if reauthenticate():
                    print("[INFO] Reauthentication succeeded; retrying the API request.")
                    continue
                print("[ERROR] Reauthentication failed; the API request will not be retried.")
        elif resp.status_code == 401 and reauth_attempted:
            auth_type = getattr(session, "_sdwan_auth_type", "project")
            print(
                f"[ERROR] API request is still unauthorized after refreshing "
                f"{auth_type} authentication. Replace or verify the credential."
            )

        # If we get redirected or HTML, it's often "not authenticated" in 20.18
        # (You can choose to treat it as a hard failure here or let callers decide.)
        if resp.status_code in (301, 302, 303, 307, 308) or _looks_like_html(resp):
            # Return it so caller can print body / decide, but it's now detectable.
            return resp

        if resp.status_code == 429:
            print(f"[WARN] 429 Too Many Requests for {url} - retry {attempt+1}/{max_retries} after {delay}s")
            time.sleep(delay)
            delay *= 2
            continue

        return resp

    return last_resp


def prompt_prefix():
    """Prompt consistently for report prefixes, defaulting to info."""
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


def prompt_repeat(message="\nRepeat? (y/N): "):
    answer = input(message).strip().lower()
    return answer in ("y", "yes")


def run_loop(run_once, enabled, repeat_message="\nRepeat? (y/N): "):
    while True:
        run_once()
        if not enabled or not prompt_repeat(repeat_message):
            break


def _is_html(resp: requests.Response) -> bool:
    ct = (resp.headers.get("Content-Type") or "").lower()
    if "text/html" in ct:
        return True
    head = (resp.text or "")[:200].lower()
    return "<html" in head or "<!doctype html" in head


@dataclass
class AuthResult:
    ok: bool
    should_fallback: bool
    reason: str
    status_code: Optional[int] = None


def _decode_jwt_payload(token: str) -> Dict[str, Any]:
    """Decode JWT claims without treating the result as signature validation."""
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        raise ValueError("PAT is not a three-part JWT")

    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        claims = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise ValueError("PAT contains an invalid JWT payload") from exc

    if not isinstance(claims, dict):
        raise ValueError("PAT JWT payload is not a JSON object")
    return claims


def _apply_pat_auth(
    session: requests.Session,
    project_config: Dict[str, Any],
) -> None:
    """Load a Manager-generated PAT from keyring and apply its JWT headers."""
    service = project_config["keyring_service"]
    keyring_id = project_config.get("pat_keyring_id", "pat")
    token = keyring.get_password(service, keyring_id)
    if not token:
        raise ValueError(
            f"No PAT found in keyring for service '{service}' and key '{keyring_id}'"
        )

    token = token.strip()
    claims = _decode_jwt_payload(token)
    expires_at = claims.get("exp")
    if expires_at is not None:
        try:
            expired = float(expires_at) <= time.time()
        except (TypeError, ValueError) as exc:
            raise ValueError("PAT JWT has an invalid 'exp' claim") from exc
        if expired:
            raise ValueError("PAT has expired; generate and store a new API token")

    csrf = claims.get("csrf")
    if not isinstance(csrf, str) or not csrf.strip():
        raise ValueError("PAT JWT is missing the 'csrf' claim required for API writes")

    session.headers["Authorization"] = f"Bearer {token}"
    session.headers["X-XSRF-TOKEN"] = csrf.strip()
    session.cookies.clear()

def _jwt_login(
    s: requests.Session,
    base: str,
    username: str,
    password: str,
    verify: bool,
    duration: int = 1800,
) -> AuthResult:
    url = f"{base.rstrip('/')}/jwt/login"

    try:
        r = s.post(
            url,
            json={"username": username, "password": password, "duration": duration},
            headers={"Content-Type": "application/json"},
            verify=verify,
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException as e:
        return AuthResult(False, False, f"request exception: {e}")

    sc = r.status_code
    head = (r.text or "").lower()[:200]

    # Not supported on older vManage
    if sc in (404, 405):
        return AuthResult(False, True, "JWT endpoint not supported (404/405)", sc)

    # Wrong creds / MFA / forbidden: DO NOT FALL BACK or you'll burn more attempts
    if sc in (401, 403):
        return AuthResult(False, False, "JWT rejected (likely bad creds/PIN or forbidden)", sc)

    # If HTML, you're likely hitting GUI/SSO/proxy. You may choose fallback, but it's risky for lockouts.
    if "<html" in head:
        return AuthResult(False, False, "JWT returned HTML (likely wrong endpoint/SSO/proxy) - not falling back to avoid lockout", sc)

    if sc != 200:
        # Unknown failure. Safer to NOT fallback automatically.
        return AuthResult(False, False, f"JWT unexpected status {sc} - not falling back to avoid lockout", sc)

    try:
        j = r.json()
    except Exception:
        return AuthResult(False, False, "JWT response not JSON - not falling back to avoid lockout", sc)

    token = j.get("access_token") or j.get("token") or j.get("accessToken")
    if not token:
        return AuthResult(False, False, f"JWT token missing in JSON - not falling back. keys={list(j.keys())}", sc)

    s.headers.update({"Authorization": f"Bearer {token}"})
    csrf = j.get("csrf")
    if csrf:
        s.headers["X-XSRF-TOKEN"] = csrf
    return AuthResult(True, False, "JWT success", sc)

def _session_login_and_xsrf(s: requests.Session, base: str, username: str, password: str, verify: bool) -> None:
    # 1) Login
    try:
        r = s.post(
            f"{base}/j_security_check",
            data={"j_username": username, "j_password": password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            verify=verify,
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException as e:
        raise SystemExit(f"[ERROR] Session login request failed: {e}")

    # Some setups return 200/302 but still not actually authenticated for dataservice.
    if "JSESSIONID" not in s.cookies.get_dict():
        snippet = (r.text or "")[:250].replace("\n", " ")
        raise SystemExit(f"[ERROR] Session login failed (no JSESSIONID). status={r.status_code} body~={snippet}")

    # 2) Get XSRF token (use json=true, handle redirects explicitly)
    try:
        t = s.get(
            f"{base}/dataservice/client/token?json=true",
            verify=verify,
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException as e:
        raise SystemExit(f"[ERROR] Failed to get XSRF token: {e}")

    if t.status_code != 200 or _is_html(t):
        loc = t.headers.get("Location", "")
        snippet = (t.text or "")[:250].replace("\n", " ")
        raise SystemExit(
            f"[ERROR] Failed to get XSRF token. status={t.status_code} "
            f"location={loc} body~={snippet}"
        )

    # token can be {"token":"..."} or plain text depending on build
    try:
        xsrf = t.json().get("token")
    except Exception:
        xsrf = t.text.strip()

    if not xsrf:
        snippet = (t.text or "")[:250].replace("\n", " ")
        raise SystemExit(f"[ERROR] XSRF token missing/invalid. body~={snippet}")

    s.headers["X-XSRF-TOKEN"] = xsrf
    #s.headers["Accept"] = "*/*"

def authenticate(project_config):
    base = project_config["vmanage_host"].rstrip("/")
    auth_type = str(project_config.get("auth_type", "password")).strip().lower()
    keyring_service = project_config["keyring_service"]
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    verify = False
    s = requests.Session()
    s.headers.update({"User-Agent": "sdwan-api/compat"})

    if auth_type == "pat":
        pat_keyring_id = project_config.get("pat_keyring_id", "pat")
        print(f"\nPAT credential for {base} (keyring key: {pat_keyring_id}):\n")
        try:
            _apply_pat_auth(s, project_config)
        except (KeyError, ValueError, keyring.errors.KeyringError) as exc:
            raise SystemExit(f"[ERROR] PAT authentication setup failed: {exc}") from exc

        def reauthenticate() -> bool:
            s.headers.pop("Authorization", None)
            s.headers.pop("X-XSRF-TOKEN", None)
            try:
                _apply_pat_auth(s, project_config)
            except (KeyError, ValueError, keyring.errors.KeyringError) as exc:
                print(f"[ERROR] Could not reload PAT from keyring: {exc}")
                return False
            print("[INFO] Reloaded PAT from keyring.")
            return True

        s._sdwan_reauthenticate = reauthenticate
        s._sdwan_auth_type = "pat"
        print("Authenticated with PAT.")
    elif auth_type == "password":
        keyring_id = project_config["keyring_id"]
        requires_pin = project_config.get("requires_pin", False)
        jwt_duration = int(project_config.get("jwt_duration", 1800))

        cache = AuthCache(project_config)

        def reauthenticate() -> bool:
            cache.invalidate()
            s.headers.pop("Authorization", None)
            s.headers.pop("X-XSRF-TOKEN", None)
            s.cookies.clear()
            print(f"\nCredential for {base} ({keyring_id}):\n")
            fresh_secret = keyring.get_password(keyring_service, keyring_id)
            if not fresh_secret:
                print(
                    f"[ERROR] No keyring secret found for service '{keyring_service}' "
                    f"and user '{keyring_id}'."
                )
                return False
            fresh_pin = getpass.getpass(keyring_id + " Okta pin: ") if requires_pin else ""
            login_started = time.time()
            refreshed = _jwt_login(
                s, base, keyring_id, fresh_secret + fresh_pin, verify,
                duration=jwt_duration,
            )
            if refreshed.ok:
                print("Authenticated via JWT.")
            else:
                print(f"[JWT] {refreshed.reason} (status={refreshed.status_code})")
                if not refreshed.should_fallback:
                    return False
                try:
                    _session_login_and_xsrf(
                        s, base, keyring_id, fresh_secret + fresh_pin, verify
                    )
                except SystemExit as exc:
                    print(str(exc))
                    return False
                print("[XSRF] Authenticated via session (JSESSIONID + XSRF).")
            cache.save(s, login_started)
            return True

        s._sdwan_reauthenticate = reauthenticate
        s._sdwan_auth_type = "password"
        reused_cache = cache.restore(s)
        if reused_cache:
            age_minutes, age_seconds = divmod(cache.age_seconds, 60)
            remaining_minutes, remaining_seconds = divmod(cache.remaining_seconds, 60)
            print(
                f"[INFO] Trying cached authentication "
                f"(age: {age_minutes}m {age_seconds:02d}s; "
                f"reuse remaining: {remaining_minutes}m {remaining_seconds:02d}s)."
            )
        elif not reauthenticate():
            raise SystemExit("[ERROR] Authentication failed (not attempting further logins).")
    else:
        raise SystemExit(
            f"[ERROR] Unsupported auth_type '{auth_type}'. Valid options: password, pat"
        )

    # Test device list
    try:
        r = s.get(f"{base}/dataservice/device", verify=verify, timeout=30, allow_redirects=False)
    except requests.RequestException as e:
        raise SystemExit(f"[ERROR] /dataservice/device request failed: {e}")
    # Validate cached credentials before prompting for a new PIN. Network/server
    # failures do not trigger another login; only explicit auth failures do.
    if auth_type == "password" and reused_cache and (
        r.status_code in (401, 403, 301, 302, 303, 307, 308)
        or (r.status_code == 200 and _is_html(r))
    ):
        print("[INFO] Cached authentication was rejected; signing in again.")
        if not reauthenticate():
            raise SystemExit("[ERROR] Authentication failed (not attempting further logins).")
        try:
            r = s.get(f"{base}/dataservice/device", verify=verify, timeout=30, allow_redirects=False)
        except requests.RequestException as e:
            raise SystemExit(f"[ERROR] /dataservice/device request failed: {e}")
    if auth_type == "password" and (
        r.status_code in (401, 403, 301, 302, 303, 307, 308)
        or (r.status_code == 200 and _is_html(r))
    ):
        cache.invalidate()
    if r.status_code != 200 or _is_html(r):
        loc = r.headers.get("Location", "")
        snippet = (r.text or "")[:250].replace("\n", " ")
        raise SystemExit(f"[ERROR] /dataservice/device failed. status={r.status_code} location={loc} body~={snippet}")

    devices = r.json().get("data", [])
    return s, devices


def prompt_for_system_ip_filter(devices: List[Dict[str, Any]]) -> Optional[Set[str]]:
    filter_input = input(
        "Enter comma-separated system IPs to include (leave blank for all): "
    ).strip()

    filtered_sys_ips = set(ip.strip() for ip in filter_input.split(",")) if filter_input else None

    if filtered_sys_ips:
        print(f"[INFO] Filtering to {len(filtered_sys_ips)} system IP(s)\n")
        known_ips = {d.get("system-ip") for d in devices if d.get("system-ip")}
        invalid = filtered_sys_ips - known_ips
        if invalid:
            print(f"[WARN] These system IP(s) were not found in /device: {sorted(invalid)}\n")
    else:
        print("[INFO] No filter entered -> scanning ALL devices\n")

    return filtered_sys_ips

def get_omp_routes(session, system_ip, vmanage_host):
    url = f"{vmanage_host}/dataservice/device/omp/routes/received?deviceId={system_ip}"
    resp = api_get_with_backoff(session, url, timeout=90)


    if resp.status_code != 200:
        raise Exception(f"Failed to fetch OMP routes for {system_ip}: {resp.status_code}\n{resp.text}")

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"\nInvalid JSON received from {system_ip}")

    if "data" not in data:
        raise Exception(f"\nMissing 'data' field in response from {system_ip}")

    return data["data"]

def get_bfd_sessions(session, system_ip, vmanage_host):
    url = f"{vmanage_host}/dataservice/device/bfd/sessions?deviceId={system_ip}"
    #resp = session.get(url, verify=False)
    resp = api_get_with_backoff(session, url, timeout=90)

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch BFD sessions for {system_ip}: {resp.status_code}\n{resp.text}")

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON from {system_ip}")

    if "data" not in data:
        raise Exception(f"Missing 'data' field in BFD response from {system_ip}")

    return data["data"]

def get_bgp_routes(session, system_ip, vmanage_host):
    url = f"{vmanage_host}/dataservice/device/bgp/routes?deviceId={system_ip}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch BGP routes for {system_ip}: {resp.status_code}\n{resp.text}")

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"\nInvalid JSON received from {system_ip}")

    if "data" not in data:
        raise Exception(f"\nMissing 'data' field in response from {system_ip}")

    return data["data"]

def get_eigrp_routes(session, system_ip, vmanage_host):
    url = f"{vmanage_host}/dataservice/device/eigrp/route?deviceId={system_ip}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch EIGRP routes for {system_ip}: {resp.status_code}\n{resp.text}")

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"\nInvalid JSON received from {system_ip}")

    if "data" not in data:
        raise Exception(f"\nMissing 'data' field in response from {system_ip}")

    return data["data"]

def _get_control_connection_data(session, url, system_ip, source):
    resp = api_get_with_backoff(session, url)

    if resp is None:
        raise Exception(
            f"Failed to fetch {source} Control Connections for {system_ip}: "
            "no response"
        )
    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch {source} Control Connections for {system_ip}: "
            f"{resp.status_code}\n{resp.text}"
        )

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"\nInvalid {source} Control Connections JSON received from {system_ip}")

    if not isinstance(data, dict) or "data" not in data:
        raise Exception(
            f"\nMissing 'data' field in {source} Control Connections response "
            f"from {system_ip}"
        )
    if not isinstance(data["data"], list):
        raise Exception(
            f"\nInvalid 'data' field in {source} Control Connections response "
            f"from {system_ip}"
        )

    return data["data"]


def get_ctl_cx(session, system_ip, vmanage_host):
    base = vmanage_host.rstrip("/")
    realtime_url = (
        f"{base}/dataservice/device/control/connections?deviceId={system_ip}"
    )
    realtime_data = _get_control_connection_data(
        session, realtime_url, system_ip, "real-time"
    )
    if realtime_data:
        return realtime_data

    print(
        f"[WARN] Real-time Control Connections returned no records for {system_ip}; "
        "checking the synchronized vManage view."
    )
    synced_url = (
        f"{base}/dataservice/device/control/synced/connections?deviceId={system_ip}"
    )
    try:
        synced_data = _get_control_connection_data(
            session, synced_url, system_ip, "synchronized"
        )
    except Exception as exc:
        print(f"[WARN] Synchronized Control Connections fallback failed: {exc}")
        return realtime_data

    if synced_data:
        print(
            f"[INFO] Using {len(synced_data)} synchronized Control Connection "
            f"record(s) for {system_ip}."
        )
    else:
        print(
            f"[WARN] Synchronized Control Connections also returned no records "
            f"for {system_ip}."
        )
    return synced_data


def get_orchestrator_cx(session, system_ip, vmanage_host):
    url = f"{vmanage_host}/dataservice/device/orchestrator/connections?deviceId={system_ip}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch Orchestrator Connections for {system_ip}: "
            f"{resp.status_code}\n{resp.text}"
        )

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"\nInvalid JSON received from {system_ip}")

    if "data" not in data:
        raise Exception(f"\nMissing 'data' field in response from {system_ip}")

    return data["data"]


def get_tasks(session, vmanage_host):
    url = f"{vmanage_host}/dataservice/device/action/status/tasks"
    resp = session.get(url, verify=False)

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch tasks. HTTP {resp.status_code}: {resp.text}")
    #print("\n")
    #print(resp.url)
    #print(resp.json())
    return resp.json().get('runningTasks', [])


def reboot_devices(session, devices: List[Dict[str, Any]], vmanage_host: str) -> str:
    """
    Reboot one or more devices via:
        POST /dataservice/device/action/reboot

    Cisco's reboot payload expects:
      - action: "reboot"
      - deviceType: one type per request (for example "vedge")
      - devices: [{deviceIP, deviceId}]

    This helper only supports a single device personality per call.
    """
    if not devices:
        raise Exception("No devices provided for reboot.")

    payload_devices = []
    personality = None

    for device in devices:
        system_ip = device.get("system-ip")
        device_id = device.get("uuid") or device.get("deviceId")
        device_personality = (device.get("personality") or "").strip().lower()
        hostname = device.get("host-name", "unknown")

        if not system_ip:
            raise Exception(f"Device {hostname} has no system-ip.")
        if not device_id:
            raise Exception(f"Device {hostname} ({system_ip}) has no uuid/deviceId.")
        if not device_personality:
            raise Exception(f"Device {hostname} ({system_ip}) has no personality.")

        if personality is None:
            personality = device_personality
        elif personality != device_personality:
            raise Exception(
                f"Mixed device personalities are not supported in one reboot request: "
                f"{personality} vs {device_personality}"
            )

        payload_devices.append(
            {
                "deviceIP": system_ip,
                "deviceId": device_id,
            }
        )

    url = f"{vmanage_host.rstrip('/')}/dataservice/device/action/reboot"
    payload = {
        "action": "reboot",
        "deviceType": personality,
        "devices": payload_devices,
    }

    try:
        resp = session.post(
            url,
            json=payload,
            verify=False,
            timeout=90,
            allow_redirects=False,
        )
    except Exception as e:
        raise Exception(f"Request error during reboot: {e}")

    if resp.status_code != 200:
        raise Exception(
            f"Failed to request reboot. HTTP {resp.status_code}: "
            f"{resp.text[:500]}"
        )

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON returned from reboot API: {resp.text[:500]}")

    task_id = data.get("id")
    if not task_id:
        raise Exception(
            "Reboot API response missing task id: "
            f"{json.dumps(data)[:500]}"
        )

    return task_id

# === UX 2.0 Configuration Group helper APIs (Cisco SD-WAN vManage 20.15+) ===

def get_config_groups(session, vmanage_host):
    """
    Return all UX 2.0 configuration groups.
    Response shape (varies by version): usually {'items': [...]} or list.
    """
    url = f"{vmanage_host}/dataservice/v1/config-group"
    #resp = session.get(url, verify=False)
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch configuration groups. HTTP {resp.status_code}: {resp.text}")
    data = resp.json()
    if isinstance(data, dict):
        return data.get("items") or data.get("data") or []
    #print(data)
    return data or []


def get_config_group_devices(session, vmanage_host, config_group_id):
    """
    Return full device association objects for a configuration group (20.15+).
    Each item provides 'id' (Device ID) and 'deviceIP' (system-ip).
    """
    url = f"{vmanage_host}/dataservice/v1/config-group/{config_group_id}/device/associate"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch device associations for configuration group {config_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    data = resp.json()
    if isinstance(data, dict):
        return data.get("devices") or data.get("items") or data.get("data") or []
    return data or []


def get_config_group_device_variables_schema(session, vmanage_host, config_group_id):
    """Return group variable definitions, including sub-feature variables."""
    url = f"{vmanage_host}/dataservice/v1/config-group/{config_group_id}/device/variables/schema?all=true"
    resp = api_get_with_backoff(session, url)
    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch variable schema for configuration group {config_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json()


def get_config_group_device_variables(session, vmanage_host, config_group_id):
    """Return per-device variable values for a configuration group."""
    url = f"{vmanage_host}/dataservice/v1/config-group/{config_group_id}/device/variables"
    resp = api_get_with_backoff(session, url)
    
    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch device variables for configuration group {config_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    #print(resp.json())
    return resp.json()


def get_policy_groups(session, vmanage_host, solution="sdwan"):
    """Return UX 2.0 policy groups, optionally filtered by solution."""
    url = f"{vmanage_host}/dataservice/v1/policy-group"
    if solution:
        url = f"{url}?solution={solution}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(f"Failed to fetch policy groups. HTTP {resp.status_code}: {resp.text}")
    data = resp.json()
    if isinstance(data, dict):
        return data.get("items") or data.get("data") or []
    return data or []


def get_policy_group_devices(session, vmanage_host, policy_group_id):
    """
    Return full device association objects for a policy group.
    Each item usually provides 'id' (Device ID).
    """
    url = f"{vmanage_host}/dataservice/v1/policy-group/{policy_group_id}/device/associate"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch device associations for policy group {policy_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    data = resp.json()
    if isinstance(data, dict):
        return data.get("devices") or data.get("items") or data.get("data") or []
    return data or []


def get_policy_group_device_variables(session, vmanage_host, policy_group_id, device_ids=None):
    """Return per-device variable values for a policy group."""
    url = f"{vmanage_host}/dataservice/v1/policy-group/{policy_group_id}/device/variables"
    if device_ids:
        resp = session.post(
            url,
            json={
                "deviceIds": device_ids,
                "suggestions": True,
            },
            verify=False,
            timeout=60,
            allow_redirects=False,
        )
    else:
        resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch device variables for policy group {policy_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json()


def get_policy_group_device_variables_schema(session, vmanage_host, policy_group_id):
    """Return the variables schema for a policy group."""
    url = f"{vmanage_host}/dataservice/v1/policy-group/{policy_group_id}/device/variables/schema"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch device variable schema for policy group {policy_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json()


def get_application_priority_profile(session, vmanage_host, application_priority_id):
    """Return an application-priority feature profile with parcel details when available."""
    url = (
        f"{vmanage_host}/dataservice/v1/feature-profile/sdwan/"
        f"application-priority/{application_priority_id}?details=true"
    )
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch application-priority profile {application_priority_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json()


def get_sdwan_feature_profile_parcels(session, vmanage_host, profile_type, profile_id, parcel_path):
    """Return parcels for an SD-WAN feature profile parcel collection path."""
    url = f"{vmanage_host}/dataservice/v1/feature-profile/sdwan/{profile_type}/{profile_id}/{parcel_path}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch {profile_type} {parcel_path} parcels for {profile_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json()


def get_sdwan_feature_profile_parcel(session, vmanage_host, profile_type, profile_id, parcel_path, parcel_id):
    """Return one SD-WAN feature profile parcel with its complete update payload."""
    url = f"{vmanage_host}/dataservice/v1/feature-profile/sdwan/{profile_type}/{profile_id}/{parcel_path}/{parcel_id}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        raise Exception(
            f"Failed to fetch {profile_type} {parcel_path} parcel {parcel_id} "
            f"for {profile_id}. HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json()


def put_sdwan_feature_profile_parcel(session, vmanage_host, profile_type, profile_id, parcel_path, parcel_id, payload):
    """Update an SD-WAN feature profile parcel."""
    url = f"{vmanage_host}/dataservice/v1/feature-profile/sdwan/{profile_type}/{profile_id}/{parcel_path}/{parcel_id}"
    resp = session.put(
        url,
        json=payload,
        verify=False,
        timeout=60,
        allow_redirects=False,
    )

    if resp.status_code != 200:
        raise Exception(
            f"Failed to update {profile_type} {parcel_path} parcel {parcel_id} "
            f"for {profile_id}. HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json() if resp.text.strip() else {}


def put_application_priority_traffic_policy(session, vmanage_host, application_priority_id, traffic_policy_id, payload):
    """Update a traffic-policy parcel for an application-priority feature profile."""
    return put_sdwan_feature_profile_parcel(
        session,
        vmanage_host,
        "application-priority",
        application_priority_id,
        "traffic-policy",
        traffic_policy_id,
        payload,
    )


def deploy_policy_group_devices(session, vmanage_host, policy_group_id, payload):
    """Deploy a policy group to selected devices."""
    url = f"{vmanage_host}/dataservice/v1/policy-group/{policy_group_id}/device/deploy"
    resp = session.post(
        url,
        json=payload,
        verify=False,
        timeout=60,
        allow_redirects=False,
    )

    if resp.status_code != 200:
        raise Exception(
            f"Failed to deploy policy group {policy_group_id}. "
            f"HTTP {resp.status_code}: {resp.text}"
        )
    return resp.json() if resp.text.strip() else {}


def get_ios_conf(session, device_uuid, vmanage_host):
    """
    Fetch IOS-XE SD-WAN running config ('show running-config') by device UUID.
    """
    url = f"{vmanage_host}/dataservice/v1/device/runningIosCliConfig/{device_uuid}"
    resp = api_get_with_backoff(session, url)

    # At this point resp is always a Response (or an exception was raised earlier)
    if resp.status_code != 200:
        try:
            err_data = resp.json()
        except ValueError:
            err_data = resp.text

        raise Exception(
            f"Failed to fetch running config for {device_uuid}: "
            f"HTTP {resp.status_code} - {err_data}"
        )

    try:
        data = resp.json()
    except ValueError:
        raise Exception(
            f"Invalid JSON received for {device_uuid}: {resp.text[:200]}"
        )

    # vManage may return an "error" object instead of CLI config
    if isinstance(data, dict) and "error" in data:
        err = data["error"]
        if isinstance(err, dict):
            details = err.get("details") or err.get("message") or str(err)
        else:
            details = str(err)
        raise Exception(
            f"vManage error for {device_uuid}: {details}"
        )

    field = "runningIosCliConfig"
    if field not in data:
        raise Exception(
            f"Missing '{field}' field in response for {device_uuid}. "
            f"Raw data: {str(data)[:200]}"
        )

    return data[field]


def get_rendered_conf(session, uuid, vmanage_host):
    url = f"{vmanage_host}/dataservice/template/config/running/{uuid}"
    resp = api_get_with_backoff(session, url)

    if resp.status_code != 200:
        # Try to surface useful details from JSON error if present
        try:
            err_data = resp.json()
        except ValueError:
            err_data = resp.text

        raise Exception(
            f"Failed to fetch running config for {uuid}: "
            f"HTTP {resp.status_code} - {err_data}"
        )

    try:
        data = resp.json()
    except ValueError:
        raise Exception(f"Invalid JSON received for {uuid}: {resp.text[:200]}")

    # Some vManage responses use an "error" object instead of config
    if isinstance(data, dict) and "error" in data:
        raise Exception(
            f"vManage error for {uuid}: {data['error']}"
        )

    if "config" not in data:
        raise Exception(
            f"Missing 'config' field in response for {uuid}. "
            f"Raw data: {str(data)[:200]}"
        )

    return data["config"]


def get_device_config(session, base_url, device,
                      max_retries=5, backoff_factor=1.0):
    """
    Fetch device running configuration using:
        GET /dataservice/device/config?deviceId=<deviceId>

    Note: In the vManage API, `deviceId` is defined as a list-type parameter,
    but we just pass a single deviceId per call:
        ?deviceId=<single-id>

    Args:
        session: Authenticated requests.Session to vManage.
        base_url: e.g. "https://vmanage.example.com"
        device: dict from /dataservice/device (must contain deviceId).
        max_retries: Backoff retry count for HTTP 429.
        backoff_factor: Initial backoff delay in seconds.

    Returns:
        str: Running configuration as plain text.

    Raises:
        Exception: if the request fails.
    """

    device_id = device.get("deviceId")
    hostname  = device.get("host-name", "unknown")
    system_ip = device.get("system-ip", "unknown")
    model     = (device.get("device-model") or "").upper()

    if not device_id:
        raise Exception(f"Device {hostname} ({system_ip}) has no deviceId")

    # /dataservice/device/config expects deviceId as query param, not in the path
    path = "/dataservice/device/config"
    url  = f"{base_url}{path}?deviceId={device_id}"

    print(f"[INFO] Fetching config for {hostname} ({system_ip}, {model})")
    print(f"[INFO] URL: {url}")
    
    #Temporarily override Accept header
    #original_accept = session.headers.get("Accept")
    #session.headers["Accept"] = "text/plain"

    try:
        resp = api_get_with_backoff(
            session,
            url,
            max_retries=max_retries,
            backoff_factor=backoff_factor,
        )
    except Exception as e:
        raise Exception(
            f"Request error fetching config for {hostname} ({system_ip}): {e}"
        )

    if not resp.ok:
        raise Exception(
            f"HTTP {resp.status_code} for {hostname} ({system_ip}): {resp.text}"
        )

    # This endpoint returns raw config text, not JSON
    return resp.text
