"""Short-lived, account-scoped cache for Manager API authentication."""

import base64
import hashlib
import json
import math
import os
import tempfile
import time
from pathlib import Path

from requests.cookies import create_cookie

CACHE_DIR = Path(__file__).resolve().parent / ".auth_cache"
MAX_AGE = 25 * 60
EXPIRY_MARGIN = 5 * 60
AUTH_HEADERS = ("Authorization", "X-XSRF-TOKEN")
COOKIE_FIELDS = (
    "name", "value", "domain", "path", "secure", "expires", "discard",
    "version", "port", "comment", "comment_url", "rfc2109",
)


class AuthCache:
    def __init__(self, config):
        identity = [
            config["vmanage_host"].rstrip("/"), config["keyring_service"],
            config["keyring_id"], bool(config.get("requires_pin", False)),
        ]
        digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        self.path = CACHE_DIR / f"{digest}.json"
        self.duration = int(config.get("jwt_duration", 1800))
        self.enabled = config.get("auth_cache", True)

    def invalidate(self):
        if self.enabled:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                print("[WARN] Could not remove the authentication cache.")

    def restore(self, session):
        if not self.enabled:
            return False
        try:
            entry = json.loads(self.path.read_text())
            now = time.time()
            created = float(entry["created_at"])
            expires = float(entry["reuse_until"])
            if not (math.isfinite(created) and math.isfinite(expires)):
                raise ValueError("Invalid cache time")
            if not (0 <= now - created < MAX_AGE and now < expires):
                self.invalidate()
                return False
            headers = entry["headers"]
            if not isinstance(headers, dict) or any(
                k not in AUTH_HEADERS or not isinstance(v, str) or '\n' in v or '\r' in v
                for k, v in headers.items()
            ):
                raise ValueError("Invalid headers")
            cookies = [create_cookie(**cookie) for cookie in entry["cookies"]]
            if not headers.get("Authorization") and not any(c.name == "JSESSIONID" for c in cookies):
                raise ValueError("Missing credentials")
            # Respect a shorter duration configured since this cache was written.
            if headers.get("Authorization") and now >= created + self.duration - EXPIRY_MARGIN:
                self.invalidate()
                return False
            session.headers.update(headers)
            for cookie in cookies:
                session.cookies.set_cookie(cookie)
            reuse_until = min(expires, created + MAX_AGE)
            if headers.get("Authorization"):
                reuse_until = min(reuse_until, created + self.duration - EXPIRY_MARGIN)
            self.age_seconds = int(now - created)
            self.remaining_seconds = max(0, int(reuse_until - now))
            return True
        except FileNotFoundError:
            return False
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.invalidate()
            return False

    def save(self, session, created_at):
        if not self.enabled:
            return
        headers = {k: session.headers[k] for k in AUTH_HEADERS if session.headers.get(k)}
        # A successful login must actually have supplied authentication material.
        if not headers:
            return
        temporary = None
        try:
            cookies = [dict((key, getattr(c, key)) for key in COOKIE_FIELDS) for c in session.cookies]
            if not headers.get("Authorization") and not any(c["name"] == "JSESSIONID" for c in cookies):
                return
            reuse_until = created_at + MAX_AGE
            if headers.get("Authorization"):
                reuse_until = min(reuse_until, created_at + self.duration - EXPIRY_MARGIN)
                token = headers["Authorization"].removeprefix("Bearer ")
                try:
                    payload = token.split('.')[1]
                    claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
                    if "exp" in claims:
                        expiry = float(claims["exp"])
                        if not math.isfinite(expiry):
                            return
                        reuse_until = min(reuse_until, expiry - EXPIRY_MARGIN)
                except (ValueError, IndexError, TypeError, AttributeError):
                    # Opaque tokens still obey the requested duration and age cap.
                    pass
            for cookie in cookies:
                if cookie["expires"] is not None:
                    reuse_until = min(reuse_until, cookie["expires"] - EXPIRY_MARGIN)
            if reuse_until <= time.time():
                return
            entry = {"created_at": created_at, "reuse_until": reuse_until,
                     "headers": headers, "cookies": cookies}
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                os.chmod(temporary, 0o600)
                json.dump(entry, handle)
            os.replace(temporary, self.path)
        except (OSError, TypeError, ValueError):
            print("[WARN] Could not save authentication cache; login remains usable for this run.")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
