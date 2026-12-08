#!/usr/bin/env python3
"""
get_db_backup.py

keying password + pin is NOT supported

1. Runs vManage DB backup using your existing Py_ssh.run_batch()
2. Parses output:
      Successfully saved backup to /opt/data/backup/<file>.tar.gz
3. Downloads the .tar.gz via SFTP
4. Uses SAME project credential from settings.json keyring_service + keyring_id
"""

import sys
import re
import argparse
from datetime import datetime
from pathlib import Path

import paramiko
import keyring

from conf import DEFAULT_PROJECT, PROJECT_CONFIG

try:
    from netmiko import ConnectHandler
except Exception:
    ConnectHandler = None  # type: ignore[assignment]


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT_ROOT))
#print(f"[INFO] PROJECT_ROOT={PROJECT_ROOT}")

from Py_ssh.py_ssh import run_batch, _print_summary  # type: ignore


# Matches real vManage output:
# Successfully saved backup to /opt/data/backup/backup2026130.tar.gz
SAVED_RE = re.compile(r"Successfully saved (?:backup|database) to\s+(?P<path>\S+)", re.IGNORECASE)


# ------------------------------------------------------------
# Helpers
# ------------------------------------------------------------

def newest_output_file(output_dir: Path) -> Path:
    """Find most recent CLI output file created by run_batch()."""

    txts = list(output_dir.rglob("*.txt"))
    candidates = txts if txts else [p for p in output_dir.rglob("*") if p.is_file()]

    if not candidates:
        raise FileNotFoundError(f"No output files found under: {output_dir}")

    return max(candidates, key=lambda p: p.stat().st_mtime)


def try_parse_remote_tar_path(text: str) -> str | None:
    m = SAVED_RE.search(text)
    return m.group("path") if m else None


def find_latest_backup_via_vshell(
    devices,
    output_dir: Path,
    vmanage_user: str,
    keyring_service: str,
) -> str | None:
    """
    Best-effort: use vshell to find newest backup tarball.
    Returns remote path or None (never raises).
    """
    summary = run_batch(
        a=False,
        l=False,
        commands=[
            "show version",
            "vshell",
            # list newest tar.gz in /opt/data/backup; avoid glob quoting issues
            r"ls -t /opt/data/backup/*.tar.gz 2>/dev/null | head -n 1",
            "exit",
        ],
        devices=devices,
        output_dir=str(output_dir),
        archive_dir=None,
        max_workers=1,
        timeout=30,
        per_host_prefix=None,
        device_groups=None,
        default_username=vmanage_user,
        keyring_service=keyring_service,
        append="vmanage_backup_find",
        # if you added these knobs to py_ssh, use them:
        # idle_quiet=30,
        # per_cmd_timeout=120,
    )
    _print_summary(summary)

    try:
        latest = newest_output_file(output_dir)
        text = latest.read_text(errors="replace")
    except Exception as e:
        print(f"[WARN] Could not read fallback output file: {e}")
        return None

    # Try strict match first (preferred)
    m = re.search(r"(?m)^(\/opt\/data\/backup\/backup_[^\s]+\.tar\.gz)\s*$", text)
    if m:
        return m.group(1)

    # More permissive: any tar.gz under /opt/data/backup
    m2 = re.search(r"(?m)^(\/opt\/data\/backup\/[^\s]+\.tar\.gz)\s*$", text)
    if m2:
        return m2.group(1)

    # Diagnostics (no crash)
    print("[WARN] Could not parse newest tarball from vshell output.")
    print("[WARN] Things to check:")
    print("  - Does this account allow 'vshell'?")
    print("  - Does it allow reading /opt/data/backup/?")
    print("  - Did py_ssh stop reading too early (idle quiet / per-cmd timeout)?")
    print("  - Check on vManage: /var/log/nms/neo4j-backup.log")
    print("\n[DEBUG] Captured output (last ~80 lines):")
    tail = "\n".join(text.splitlines()[-80:])
    print(tail)
    return None

def get_project_credentials(config: dict) -> tuple[str, str]:
    """
    Pull username + password from keyring using settings.json settings.
    """

    service = config["keyring_service"]
    username = config["keyring_id"]

    password = keyring.get_password(service, username)

    if not password:
        raise RuntimeError(
            f"No password found in keyring!\n\n"
            f"Service : {service}\n"
            f"Username: {username}\n\n"
            "Store it first using:\n"
            f"  keyring set {service} {username}"
        )

    return username, password


def sftp_download(
    host: str,
    username: str,
    password: str,
    remote_file: str,
    local_file: Path,
    port: int = 22,
) -> None:
    """Download remote backup tarball via SFTP."""

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    ssh.connect(
        hostname=host,
        port=port,
        username=username,
        password=password,
        look_for_keys=False,
        allow_agent=False,
        timeout=30,
    )

    sftp = ssh.open_sftp()
    try:
        local_file.parent.mkdir(parents=True, exist_ok=True)
        sftp.get(remote_file, str(local_file))
    finally:
        sftp.close()
        ssh.close()


# ------------------------------------------------------------
# Main
# ------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backup vManage configuration-db and download tarball"
    )

    parser.add_argument(
        "-p",
        "--project",
        default=DEFAULT_PROJECT,
        help="Project name (default: %(default)s)",
    )

    parser.add_argument(
        "--remote-dir",
        default="/opt/data/backup",
        help="Remote backup directory (default: /opt/data/backup)",
    )

    parser.add_argument(
        "--timeout",
        type=int,
        default=3600,
        help="Backup timeout seconds (default: 3600)",
    )

    parser.add_argument(
        "--port",
        type=int,
        default=22,
        help="SSH/SFTP port (default: 22)",
    )

    args = parser.parse_args()
    project = args.project.strip().lower()

    if project not in PROJECT_CONFIG:
        print(
            f"[ERROR] Unknown project '{project}'. "
            f"Valid: {', '.join(PROJECT_CONFIG.keys())}"
        )
        return 2

    config = PROJECT_CONFIG[project]

    # Hostname/IP for SSH/SFTP (strip https:// if needed)
    vmanage_host = config["vmanage_host"].replace("https://", "").split(":")[0]

    # Timestamped remote backup name
    now = datetime.now()
    now_time = now.strftime("%Y%m%d_%H%M%S")
    exe_time = now.strftime("%Y-%m-%d %H:%M:%S")
    remote_base = f"{args.remote_dir.rstrip('/')}/backup_{now_time}"

    output_dir = Path(f"./output/dbbackup/{project}").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    devices = [{"hostname": project, "ip": vmanage_host, "device_type": "terminal_server"}]

    print("\n==================================================")
    print(f"[INFO] Project:         {project}")
    print(f"[INFO] vManage Host:    {vmanage_host}")
    print(f"[INFO] Remote Base:     {remote_base}")
    print(f"[INFO] Local Output:    {output_dir}")
    print(f"[INFO] Start Time:      {exe_time}")
    print("==================================================\n")

    # Run backup command via py_ssh
    summary = run_batch(
        a=False,
        l=False,
        commands=[
            "show version",
            f"request nms configuration-db backup path {remote_base}",
        ],
        devices=devices,
        output_dir=str(output_dir),
        archive_dir=None,
        max_workers=1,
        timeout=30,
        initial_wait=5,
        idle_quiet=180,
        per_cmd_timeout=600,
        per_host_prefix=None,
        device_groups=None,
        default_username=config["keyring_id"],          # use project username
        keyring_service=config["keyring_service"],     # use project service
        append=f"vmanage_db_backup_{now_time}",
    )

    _print_summary(summary)

    # Find newest output file written by run_batch
    latest_file = newest_output_file(output_dir)
    text = latest_file.read_text(errors="replace")

    # Parse remote tarball path
    remote_tar = try_parse_remote_tar_path(text)
    if not remote_tar:
        print("[WARN] Did not find 'Successfully saved backup to ...' in captured output.")
        print("[WARN] Falling back to querying vManage for newest /opt/data/backup/backup_*.tar.gz via vshell ...")
        remote_tar = find_latest_backup_via_vshell(
            devices=devices,
            output_dir=output_dir,
            vmanage_user=config["keyring_id"],
            keyring_service=config["keyring_service"],
        )
    if not remote_tar:
        print("[ERROR] Could not determine remote tarball path automatically.")
        print("[ERROR] Manual check:\n  vshell\n  ls -lt /opt/data/backup/ | head\n")
        return 2
    local_tar = output_dir / Path(remote_tar).name

    print("\n--------------------------------------------------")
    print(f"[INFO] Backup created:   {remote_tar}")
    print(f"[INFO] Download target:  {local_tar}")
    print("--------------------------------------------------\n")

    # Pull username/password from keyring based on project config
    ssh_user, ssh_pass = get_project_credentials(config)

    # Download tarball via SFTP
    sftp_download(
        host=vmanage_host,
        username=ssh_user,
        password=ssh_pass,
        remote_file=remote_tar,
        local_file=local_tar,
        port=args.port,
    )

    fmt = "%Y-%m-%d %H:%M:%S"
    finish_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    t1 = datetime.strptime(exe_time, fmt)
    t2 = datetime.strptime(finish_time, fmt)
    diff = t2 - t1
    print("Backup downloaded successfully!")
    print(f"  Started:      {exe_time}")
    print(f"  Finished:     {finish_time}")
    print(f"  Duration:     {diff}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
