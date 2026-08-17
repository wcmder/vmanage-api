#!/usr/bin/env python3
"""Request a JWT access token from Cisco SD-WAN Manager."""

import argparse
import getpass
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Tuple

import keyring
import requests
import urllib3

from conf import PROJECT_CONFIG


SECONDS_PER_DAY = 86_400
MAX_TOKEN_DAYS = 7


def days_to_seconds(days: float) -> int:
    """Convert a positive duration of at most seven days into seconds."""
    if days <= 0:
        raise ValueError("Token duration must be greater than zero days")
    if days > MAX_TOKEN_DAYS:
        raise ValueError(f"Token duration cannot exceed {MAX_TOKEN_DAYS} days")
    return int(days * SECONDS_PER_DAY)


def request_jwt(
    base_url: str,
    username: str,
    password: str,
    duration: int,
    verify: bool = False,
) -> Tuple[str, Dict[str, Any]]:
    """Request and return a Manager-issued JWT and the complete JSON response."""
    login_url = f"{base_url.rstrip('/')}/jwt/login"
    try:
        response = requests.post(
            login_url,
            json={
                "username": username,
                "password": password,
                "duration": duration,
            },
            headers={"Content-Type": "application/json"},
            verify=verify,
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"JWT request failed: {exc}") from exc

    if response.status_code != 200:
        snippet = (response.text or "")[:300].replace("\n", " ")
        raise RuntimeError(
            f"JWT login failed with HTTP {response.status_code}: {snippet or response.reason}"
        )

    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError("JWT login returned a non-JSON response") from exc

    token = result.get("token") or result.get("access_token") or result.get("accessToken")
    if not token:
        raise RuntimeError(f"JWT response did not contain a token; keys={list(result.keys())}")
    return str(token), result


def save_token(
    project: str,
    token: str,
    days: float,
    duration_seconds: int,
    generated_at: datetime,
) -> Path:
    """Save the token and its validity details under output/<project>/token.txt."""
    output_dir = Path("output") / project
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "token.txt"
    expires_at = generated_at + timedelta(seconds=duration_seconds)

    output_path.write_text(
        "\n".join(
            [
                f"project: {project}",
                f"generated_at_utc: {generated_at.isoformat()}",
                f"duration_days: {days:g}",
                f"duration_seconds: {duration_seconds}",
                f"expires_at_utc: {expires_at.isoformat()}",
                f"token: {token}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    output_path.chmod(0o600)
    return output_path


def prompt_yes_no(message: str) -> bool:
    """Return True only when the user explicitly answers yes."""
    return input(message).strip().lower() in {"y", "yes"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Request a JWT access token from Cisco SD-WAN Manager"
    )
    parser.add_argument("-p", "--project", default="dos", help="Project name (default: dos)")
    parser.add_argument(
        "-d",
        "--days",
        type=float,
        default=7,
        help=f"Token validity in days, up to {MAX_TOKEN_DAYS} (default: 7)",
    )
    parser.add_argument(
        "--service",
        help="Optional destination keyring service used if keyring storage is selected",
    )
    parser.add_argument(
        "--user",
        default="token",
        help="Destination keyring username (default: token)",
    )
    parser.add_argument(
        "--verify-tls",
        action="store_true",
        help="Verify the SD-WAN Manager TLS certificate",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the complete JSON response, including token and CSRF value",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    project = args.project.lower().strip()
    config = PROJECT_CONFIG.get(project)
    if config is None:
        print(
            f"[ERROR] Unknown project {project!r}. Available: {', '.join(sorted(PROJECT_CONFIG))}",
            file=sys.stderr,
        )
        return 2

    try:
        duration = days_to_seconds(args.days)
        username = config["keyring_id"]
        service = config["keyring_service"]
        password = keyring.get_password(service, username)
        if not password:
            raise RuntimeError(
                f"No keyring password found for service {service!r} and user {username!r}"
            )

        if config.get("requires_pin", False):
            password += getpass.getpass(f"{username} Okta pin: ")

        if not args.verify_tls:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        token, response_json = request_jwt(
            config["vmanage_host"],
            username,
            password,
            duration,
            verify=args.verify_tls,
        )
        generated_at = datetime.now(timezone.utc).replace(microsecond=0)
        output_path = save_token(
            project,
            token,
            args.days,
            duration,
            generated_at,
        )
    except (KeyError, ValueError, RuntimeError, keyring.errors.KeyringError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(response_json, indent=2))
    print(f"[INFO] Token saved to: {output_path}")

    if prompt_yes_no("Store JWT in keyring? (y/N): "):
        service = args.service or input("Keyring service name: ").strip()
        if not service:
            print("[ERROR] Keyring service name cannot be empty", file=sys.stderr)
            return 2
        try:
            keyring.set_password(service, args.user, token)
        except keyring.errors.KeyringError as exc:
            print(f"[ERROR] Failed to store token in keyring: {exc}", file=sys.stderr)
            return 2
        print(f"[INFO] Token stored in keyring: service={service!r}, user={args.user!r}")
    else:
        print("[INFO] Keyring storage skipped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
