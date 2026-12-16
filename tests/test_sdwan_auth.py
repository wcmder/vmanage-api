import base64
import json
import sys
import time
import types
import unittest
from unittest.mock import patch

# Keep these unit tests runnable in a minimal interpreter; production installs use
# the pinned packages from requirements.txt.
try:
    import requests  # noqa: F401
except ModuleNotFoundError:
    requests = types.ModuleType("requests")
    requests.Session = object
    requests.Response = object
    requests.exceptions = types.SimpleNamespace(RequestException=Exception)
    sys.modules["requests"] = requests

try:
    import urllib3  # noqa: F401
except ModuleNotFoundError:
    urllib3 = types.ModuleType("urllib3")
    urllib3.disable_warnings = lambda *_args, **_kwargs: None
    urllib3.exceptions = types.SimpleNamespace(InsecureRequestWarning=Warning)
    sys.modules["urllib3"] = urllib3

try:
    import keyring  # noqa: F401
except ModuleNotFoundError:
    keyring = types.ModuleType("keyring")
    keyring.get_password = lambda *_args, **_kwargs: None
    keyring.errors = types.SimpleNamespace(KeyringError=Exception)
    sys.modules["keyring"] = keyring

import sdwan_api
import get_device_info


def make_jwt(**claims):
    def encode(value):
        raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{encode({'alg': 'none'})}.{encode(claims)}.signature"


class FakeCookies:
    def __init__(self):
        self.cleared = False

    def clear(self):
        self.cleared = True


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self.text = text
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses=None):
        self.headers = {}
        self.cookies = FakeCookies()
        self.responses = list(responses or [])
        self.get_calls = 0

    def get(self, *_args, **_kwargs):
        self.get_calls += 1
        return self.responses.pop(0)


class PatAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "vmanage_host": "https://manager.example.com",
            "auth_type": "pat",
            "keyring_service": "service",
            "keyring_id": "derwc",
        }

    def test_apply_pat_sets_bearer_and_csrf_headers(self):
        token = make_jwt(csrf="csrf-value", exp=time.time() + 3600)
        session = FakeSession()

        with patch("sdwan_api.keyring.get_password", return_value=token) as lookup:
            sdwan_api._apply_pat_auth(session, self.config)

        lookup.assert_called_once_with("service", "derwc")

        self.assertEqual(session.headers["Authorization"], f"Bearer {token}")
        self.assertEqual(session.headers["X-XSRF-TOKEN"], "csrf-value")
        self.assertTrue(session.cookies.cleared)

    def test_pat_uses_keyring_id_even_with_legacy_pat_label(self):
        token = make_jwt(csrf="csrf-value", exp=time.time() + 3600)
        config = dict(self.config, pat_keyring_id="legacy-label")
        with patch("sdwan_api.keyring.get_password", return_value=token) as lookup:
            sdwan_api._apply_pat_auth(FakeSession(), config)
        lookup.assert_called_once_with("service", "derwc")

    def test_pat_refresh_uses_same_keyring_id(self):
        token = make_jwt(csrf="csrf-value", exp=time.time() + 3600)
        session = FakeSession([FakeResponse(payload={"data": []})])
        with (
            patch("sdwan_api.requests.Session", return_value=session),
            patch("sdwan_api.keyring.get_password", return_value=token) as lookup,
        ):
            sdwan_api.authenticate(self.config)
            self.assertTrue(session._sdwan_reauthenticate())
        self.assertEqual(lookup.call_count, 2)
        for call in lookup.call_args_list:
            self.assertEqual(call.args, ("service", "derwc"))

    def test_apply_pat_rejects_expired_token(self):
        token = make_jwt(csrf="csrf-value", exp=time.time() - 1)

        with patch("sdwan_api.keyring.get_password", return_value=token):
            with self.assertRaisesRegex(ValueError, "expired"):
                sdwan_api._apply_pat_auth(FakeSession(), self.config)

    def test_apply_pat_requires_csrf_claim(self):
        token = make_jwt(exp=time.time() + 3600)

        with patch("sdwan_api.keyring.get_password", return_value=token):
            with self.assertRaisesRegex(ValueError, "csrf"):
                sdwan_api._apply_pat_auth(FakeSession(), self.config)

    def test_authenticate_pat_returns_shared_session_and_devices(self):
        token = make_jwt(csrf="csrf-value", exp=time.time() + 3600)
        session = FakeSession(
            [FakeResponse(payload={"data": [{"system-ip": "192.0.2.1"}]})]
        )

        with (
            patch("sdwan_api.requests.Session", return_value=session),
            patch("sdwan_api.keyring.get_password", return_value=token),
        ):
            result_session, devices = sdwan_api.authenticate(self.config)

        self.assertIs(result_session, session)
        self.assertEqual(devices, [{"system-ip": "192.0.2.1"}])
        self.assertEqual(session._sdwan_auth_type, "pat")

    def test_pat_success_message_requires_successful_device_request(self):
        token = make_jwt(csrf="csrf-value", exp=time.time() + 3600)
        for outcome in ("success", "timeout", "unauthorized"):
            with self.subTest(outcome=outcome):
                session = FakeSession()
                def device_request(*args, **kwargs):
                    self.assertFalse(any(
                        call.args == ("Authenticated with PAT.",)
                        for call in printed.call_args_list
                    ))
                    if outcome == "timeout":
                        raise sdwan_api.requests.exceptions.RequestException("timed out")
                    return FakeResponse(200 if outcome == "success" else 401,
                                        payload={"data": []})
                with (
                    patch("sdwan_api.requests.Session", return_value=session),
                    patch("sdwan_api.keyring.get_password", return_value=token),
                    patch.object(session, "get", side_effect=device_request),
                    patch("builtins.print") as printed,
                ):
                    if outcome == "success":
                        sdwan_api.authenticate(self.config)
                    else:
                        with self.assertRaises(SystemExit):
                            sdwan_api.authenticate(self.config)
                successes = [call for call in printed.call_args_list
                             if call.args == ("Authenticated with PAT.",)]
                self.assertEqual(len(successes), 1 if outcome == "success" else 0)

    def test_401_reloads_authentication_and_retries_once(self):
        session = FakeSession([FakeResponse(401), FakeResponse(200)])
        refresh_count = 0

        def refresh():
            nonlocal refresh_count
            refresh_count += 1
            return True

        session._sdwan_reauthenticate = refresh
        response = sdwan_api.api_get_with_backoff(session, "https://example.test")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(refresh_count, 1)
        self.assertEqual(session.get_calls, 2)

    def test_password_authentication_still_uses_jwt_login(self):
        config = {
            "vmanage_host": "https://manager.example.com",
            "auth_type": "password",
            "keyring_service": "service",
            "keyring_id": "user",
            "requires_pin": False,
        }
        session = FakeSession([FakeResponse(payload={"data": []})])
        success = sdwan_api.AuthResult(True, False, "JWT success", 200)

        with (
            patch("sdwan_api.requests.Session", return_value=session),
            patch("sdwan_api.keyring.get_password", return_value="password"),
            patch("sdwan_api._jwt_login", return_value=success) as login,
        ):
            sdwan_api.authenticate(config)

        login.assert_called_once()
        self.assertEqual(session._sdwan_auth_type, "password")


class DeviceInfoFilterTests(unittest.TestCase):
    def test_device_info_can_filter_by_prompted_system_ip(self):
        devices = [
            {
                "host-name": "edge-1",
                "system-ip": "192.0.2.1",
                "device-model": "C8000V",
                "board-serial": "SERIAL-1",
            },
            {
                "host-name": "edge-2",
                "system-ip": "192.0.2.2",
                "device-model": "C8000V",
                "board-serial": "SERIAL-2",
            },
        ]

        with (
            patch("get_device_info.authenticate", return_value=(FakeSession(), devices)),
            patch("builtins.input", side_effect=["192.0.2.2", "1"]),
        ):
            selected_fields, results = get_device_info.get_device_field("tron")

        self.assertEqual(selected_fields, ["board-serial"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["system_ip"], "192.0.2.2")


class ControlConnectionTests(unittest.TestCase):
    def test_real_time_results_are_used_without_synced_request(self):
        realtime = [{"state": "up", "local-color": "biz-internet"}]
        session = FakeSession()

        with patch(
            "sdwan_api.api_get_with_backoff",
            return_value=FakeResponse(payload={"data": realtime}),
        ) as request:
            result = sdwan_api.get_ctl_cx(
                session, "192.0.2.1", "https://manager.example.com/"
            )

        self.assertEqual(result, realtime)
        request.assert_called_once_with(
            session,
            "https://manager.example.com/dataservice/device/control/connections"
            "?deviceId=192.0.2.1",
        )

    def test_empty_real_time_results_fall_back_to_synced_view(self):
        synced = [{"state": "up", "local-color": "mpls"}]
        responses = [
            FakeResponse(payload={"data": []}),
            FakeResponse(payload={"data": synced}),
        ]

        with patch(
            "sdwan_api.api_get_with_backoff", side_effect=responses
        ) as request:
            result = sdwan_api.get_ctl_cx(
                FakeSession(), "192.0.2.1", "https://manager.example.com"
            )

        self.assertEqual(result, synced)
        self.assertEqual(request.call_count, 2)
        self.assertIn("/device/control/connections?", request.call_args_list[0].args[1])
        self.assertIn(
            "/device/control/synced/connections?",
            request.call_args_list[1].args[1],
        )


if __name__ == "__main__":
    unittest.main()
