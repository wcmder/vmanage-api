# Private project settings

Copy `settings.example.json` to `settings.json` and edit `DEFAULT_PROJECT`,
`PROJECT_CONFIG`, `confgrps`, and `plygrps` for your environment:

```bash
cp settings.example.json settings.json
```

`settings.json` is ignored by Git. Existing scripts import the public `conf.py`
loader, which reads the private file relative to its own directory. Keep passwords
and API tokens in the operating-system keyring as before. The JSON format preserves nested group settings and uses Python’s built-in
JSON reader. Use double-quoted keys, `true`/`false`, and no comments or trailing commas.
`.env` files are also ignored if needed for other local tooling.

Existing checkouts have been migrated automatically; keep your `settings.json`
when pulling updates. A new checkout requires the copy step above.

Replacing the tracked configuration does not remove its contents from earlier
Git commits. Before publishing an existing repository, review and remove private
configuration from its history, or publish a fresh repository from the sanitized
working tree. Review other files for private data as well.

#--- new env ---
1. build a env in the code dir
   python3 -m venv venv
   source venv/bin/activate

2. install needed package - example
   pip install pandas openpyxl
   or use the requirements
   pip install -r requirements.txt

3. if using vscode
   open the Command Palette 
   search Python: select interpreter
   choose the env-diff-ip/

4. deactivate env
   deactivate


#--- air-gapped Python setup with wheelhouse ---
The offline computer must already have Python 3 installed. If it does not, download the official Python installer on an internet-connected computer and transfer it with the project. A wheelhouse contains Python modules, not the Python interpreter.

The internet-connected staging computer should use the same operating system, CPU architecture, and Python major/minor version as the air-gapped computer. For example, build Linux x86_64 Python 3.12 wheels for a Linux x86_64 Python 3.12 target. Do not build a macOS wheelhouse for Windows or Linux.

1. On the internet-connected staging computer, open the project directory and create the wheelhouse:

   Bash:

   ```bash
   python3 --version
   python3 -m pip install --upgrade pip
   mkdir -p wheelhouse
   python3 -m pip download --only-binary=:all: --dest wheelhouse -r requirements.txt
   python3 -m pip download --only-binary=:all: --dest wheelhouse pip setuptools wheel
   python3 -m pip install --dry-run --ignore-installed --no-index --find-links=wheelhouse -r requirements.txt
   ```

   PowerShell:

   ```powershell
   py -3 --version
   py -3 -m pip install --upgrade pip
   New-Item -ItemType Directory -Path wheelhouse -Force
   py -3 -m pip download --only-binary=:all: --dest wheelhouse -r requirements.txt
   py -3 -m pip download --only-binary=:all: --dest wheelhouse pip setuptools wheel
   py -3 -m pip install --dry-run --ignore-installed --no-index --find-links=wheelhouse -r requirements.txt
   ```

   `pip download` resolves and downloads the transitive dependencies as well as the modules listed directly in `requirements.txt`. `--only-binary=:all:` ensures the offline installation will not require compilers or internet access. If no compatible wheel exists, this command fails on the connected computer so the compatibility issue can be resolved before transfer.
   The `--dry-run --ignore-installed` command then verifies that `requirements.txt` can be resolved entirely from the completed `wheelhouse/`, without installing packages, relying on packages already installed on the staging computer, or contacting PyPI.

2. Transfer the entire project, including these items, to approved removable media or your authorized transfer system:

   ```text
   CiscoSDWAN-API/
   ├── requirements.txt
   ├── wheelhouse/
   └── *.py
   ```

   Bash archive command:

   ```bash
   tar -czf CiscoSDWAN-API-offline.tar.gz CiscoSDWAN-API/
   ```

   PowerShell archive command:

   ```powershell
   Compress-Archive -Path CiscoSDWAN-API -DestinationPath CiscoSDWAN-API-offline.zip
   ```

3. On the air-gapped computer, enter the transferred project directory and create a clean virtual environment:

   Bash (macOS/Linux):

   ```bash
   python3 -m venv env-csdwanapi
   source env-csdwanapi/bin/activate
   ```

   PowerShell (Windows):

   ```powershell
   py -3 -m venv env-csdwanapi
   .\env-csdwanapi\Scripts\Activate.ps1
   ```

4. From the project root containing both `requirements.txt` and `wheelhouse/`, install the packaging tools and every project dependency strictly from the local wheelhouse:

   Bash:

   ```bash
   cd /path/to/CiscoSDWAN-API
   ls requirements.txt wheelhouse
   python -m pip install --no-index --find-links=wheelhouse --upgrade pip setuptools wheel
   python -m pip install --no-index --find-links=wheelhouse -r requirements.txt
   ```

   PowerShell:

   ```powershell
   Set-Location C:\path\to\CiscoSDWAN-API
   Get-Item requirements.txt, wheelhouse
   python -m pip install --no-index --find-links=wheelhouse --upgrade pip setuptools wheel
   python -m pip install --no-index --find-links=wheelhouse -r requirements.txt
   ```

   `--no-index` prevents pip from contacting PyPI. Do not omit it on the air-gapped computer.

5. Verify the offline environment:

   Bash:

   ```bash
   python -m pip check
   python -c "import requests, urllib3, keyring, paramiko, openpyxl; print('All required modules imported successfully')"
   ```

   PowerShell:

   ```powershell
   python -m pip check
   python -c "import requests, urllib3, keyring, paramiko, openpyxl; print('All required modules imported successfully')"
   ```

6. Run a script with the environment activated, or call its Python executable directly:

   Bash:

   ```bash
   python get_interface_info.py --help
   env-csdwanapi/bin/python get_interface_info.py --help
   ```

   PowerShell:

   ```powershell
   python .\get_interface_info.py --help
   .\env-csdwanapi\Scripts\python.exe .\get_interface_info.py --help
   ```


#-- keyring (Mac and Win) --

Set keyring secrets from the command line. Replace the service and account labels
as needed; `getpass` prompts for secrets without displaying them or putting them
in shell history.

macOS:

```bash
python3 -c 'import keyring, getpass; keyring.set_password("service_name", "user_name", getpass.getpass("Password: "))'
```

Windows PowerShell:

```powershell
py -c 'import keyring, getpass; keyring.set_password("service_name", "user_name", getpass.getpass("Password: "))'
```

To store both a username and password as separate secrets under one service:

```bash
python3 -c 'import keyring, getpass; svc="svc_name"; user=getpass.getpass("Username: "); pwd=getpass.getpass("Password: "); keyring.set_password(svc, "username", user); keyring.set_password(svc, "password", pwd)'
```

On Windows PowerShell, use `py` in place of `python3` for this command.

## PAT authentication

Cisco SD-WAN Manager API tokens generated under Admin > My Profile > API Token can be used without keeping the Manager username or password in `settings.json`. The PAT is stored only in the operating-system keyring.

Store a PAT on macOS, entering it at the hidden prompt:

```bash
python3 -c 'import keyring, getpass; keyring.set_password("devnet", "pat", getpass.getpass("PAT: "))'
```

Store a PAT on Windows PowerShell:

```powershell
py -c 'import keyring, getpass; keyring.set_password("devnet", "pat", getpass.getpass("PAT: "))'
```

Enable PAT authentication for a project in `PROJECT_CONFIG` in `settings.json` (entry fragment):

```json
"example": {
    "vmanage_host": "https://manager.example.com",
    "auth_type": "pat",
    "keyring_service": "devnet",
    "keyring_id": "pat"
}
```

For PAT authentication, `keyring_service` and `keyring_id` select the stored token. Set `keyring_id` to the label used when storing the PAT (such as `pat` or your existing account label); it is required and is not sent as a Manager username. `pat_keyring_id` is no longer used. The PAT must be a three-part JWT containing `csrf`; the client installs both the `Authorization: Bearer` and `X-XSRF-TOKEN` headers. On HTTP 401, it reloads the PAT from keyring and retries once. Replace the keyring value if the token is expired, deleted, or regenerated in Manager.

Do not place a PAT in `settings.json`, command-line arguments, or an output file. `get_db_backup.py` does not support PAT authentication; it continues to require `keyring_id` and its SSH/SFTP password in keyring.


#--- diff_output ---
flags for all
1. -ap archive pre
2. -ao archive post
3. -S --no-skip ignore the DROP_KEYS list during diff
4. --out FOLDER, read PRE/POST JSON snapshots and save diffs under output/FOLDER (default: output/)

flags for omp
1. -ss skip site-id
2. -sn skip hostname
3. -si skip invalid route


#--- diff_json ---
flags for all
1. -S --no-skip ignore the IGNORE_LIST list during diff
note:
   for find the diff in the same json file per key


#--- bfd_sessions ---
The BFD sessions, BGP routes, OMP routes, EIGRP routes, and control connection scripts all use sdwan_api.prompt_prefix(). The shared prompt accepts pre/post/info and defaults to info when Enter is pressed. Custom prefixes retain the confirmation prompt.

flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. -m count the occurrence of same BFD IP
3. -r restricted, only output the bfd peers with all the system-ip during input if such
4. --loop, repeat prompts and collection without reauthenticating
5. --sys-ip FILE.csv, use all nonblank IPs in the system_ip column instead of the system-IP prompt; duplicate IPs are removed
6. --only-peer-cidr CIDR, keep a router only when it has UP BFD peers and all UP peer destination IPs (dst-ip) are within this IPv4/IPv6 network; down peers outside the CIDR are allowed
7. --only-peer-sid SITE_ID_LIST, keep a router only when it has UP BFD peers and all UP peer remote site-id values are in this comma-separated list (for example, 100,200,300); down peers outside the list are allowed

The result prefix defaults to info when Enter is pressed. With --sys-ip, -r also restricts BFD peers to the CSV selection. Missing columns, invalid IPs, and empty selections are rejected before authentication. In --loop mode, the CSV selection is reused.
The --only-peer-cidr check uses only BFD sessions whose state is up, before applying -r or -m output filtering. Any outside, missing, invalid, or unspecified UP peer destination IP excludes the router; routers with no UP sessions are also excluded. Down sessions do not affect eligibility and remain in the output subject to the existing output filters. This checks each router independently, not other routers sharing its site ID. CIDRs require a prefix length; host bits are normalized.
The --only-peer-sid check also runs before -r or -m output filtering and checks the remote peer's site-id, not the local router's site ID. Missing or invalid UP peer site IDs exclude the router. If both --only-peer-cidr and --only-peer-sid are supplied, both conditions must pass. Down sessions remain in the output subject to the existing output filters.

Example:
   python get_bfd_session.py -p project_name --sys-ip output/reports/interfaces.csv -r
   python get_bfd_session.py -p project_name --sys-ip output/reports/interfaces.csv --only-peer-cidr 10.20.0.0/16
   python get_bfd_session.py -p project_name --only-peer-sid 100,200,300


#--- ctl cx ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. -c skip system ip prompt, directly pull controllers
3. --loop, repeat prompts and collection without reauthenticating
note:
Router control connections are queried from the real-time endpoint first. If it returns no records, the script checks the synchronized vManage control-connection endpoint and clearly labels the fallback.
note:  
grep syntax to find interested public or private ip from remote color -
   grep -E "Public IP: 158\.63\.4\.(34|50).*Remote Color: public" some_control_connects.json


#--- bgp_routes ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. -l local route, exclue omp to bgp redistribtued


#--- omp_routes ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json


#--- interface_ip ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json


#--- confgrp_data ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. -a archive, move csv to archive folder


#--- plygrp_data ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. --name-contains, only export policy groups whose name contains this text
3. --solution, policy group solution filter, default sdwan
4. --outdir, output folder, default output/policy_groups_json
5. -a archive, move json to archive folder
note:
saves one JSON file per policy group. each file includes the policy group object and:
   profiles list, excluding type policy-object
   profile_values for non-policy-object profiles, including application-priority traffic-policy
   /v1/policy-group/{policyGroupId}/device/associate
   /v1/policy-group/{policyGroupId}/device/variables/schema
   /v1/policy-group/{policyGroupId}/device/variables
policy groups with no associated devices are skipped.


#--- update_confgrp ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. --group, only process one config-group name from settings.json under the selected project
3. --yes, skip confirmation prompt
4. --dry-run, build and print payloads without PUT/deploy
note:
settings.json confgrps is project-scoped:
   "confgrps": {
       "project_name": {
           "config_group_name": [
               {"device-id": "...", "variable_name": "value"}
           ]
       }
   }
the default project comes from DEFAULT_PROJECT in settings.json; add a matching confgrps entry or use -p to select a project listed under confgrps.


#--- update_plygrp ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. --group, only process one policy-group name from settings.json under the selected project
3. --yes, skip confirmation prompt
4. --dry-run, build and print payloads without PUT/deploy
note:
settings.json plygrps is project-scoped:
   "plygrps": {
       "project_name": {
           "policy_group_name": {
               "profile-type": "application-priority",
               "policy-name": "traffic-policy_name",
               "parcel-type": "traffic-policy",
               "updates": [
                   {
                       "sequence-id": 10,
                       "new-sequence-id": 20,
                       "diaInterface": ["GigabitEthernet6"]
                   },
                   {
                       "sequence-id": 20,
                       "new-sequence-id": 10
                   }
               ]
           }
       }
   }
updates supported policy parcel values. If device-id is listed, deployment is limited to those devices.
If device-id is omitted, the policy group is deployed to all of its associated devices.
supported profiles/parcels:
   application-priority: traffic-policy, qos-policy
   dns-security: dns
   embedded-security: policy, unified/ngfirewall (aliases: ngfirewall, ngfw)
   sig-security: sig
group-level selectors:
   profile-type, policy-name (exact parcel name), parcel-type, parcel-id
per-update selector:
   sequence-id
optional deployment scope:
   device-id (omit it to deploy to all devices associated with the policy group)
sequence-id limits field changes to the matching sequence.
new-sequence-id optionally changes the selected sequenceId value.
Multiple entries are applied to the same original parcel and sent in one PUT, so sequence-ID swaps are supported.


#--- device_info ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
note:
Prompts for comma-separated system IPs; press Enter to include all devices.
CSV reports are saved under output/reports/.


#--- generate_pat ---
Requests a JWT from the selected Cisco SD-WAN Manager /jwt/login endpoint.
flags
1. -p, --project, project from settings.json, default from DEFAULT_PROJECT in settings.json
2. -d, --days, token duration in days; fractional values are accepted
3. -m, --minutes, token duration in minutes
4. --service, optional destination keyring service name
5. --user, destination keyring username, default to token
6. --json, print the complete JWT response, including the CSRF value
7. --verify-tls, verify the SD-WAN Manager TLS certificate
note:
-d and -m cannot be used together. When both are omitted, the token duration defaults to 30 minutes.
The SD-WAN Manager maximum token duration is 1,800 seconds, so day values must represent 30 minutes or less.
The token, UTC generation/expiration details, and selected keyring service/username are saved to a unique output/<project>/token_<YYYYMMDD_HHMMSS_microseconds>.txt file with owner-only permissions, so later runs do not overwrite earlier tokens. If keyring storage is skipped, both keyring fields say not stored.
After saving the file, the script asks whether to store the JWT in keyring. If accepted, --user defaults to token and the script prompts for a service name when --service was omitted.
examples:
   env-csdwanapi/bin/python ./generate_pat.py -p project_name
   env-csdwanapi/bin/python ./generate_pat.py -p project_name -m 15
   env-csdwanapi/bin/python ./generate_pat.py -p project_name -d 1
   env-csdwanapi/bin/python ./generate_pat.py -p project_name --service example_jwt --user token


#--- interface_info ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. -c, --csv, save to one combined CSV file
3. -e, --excel, save to one combined Excel (.xlsx) file; globally routable public IPs in the ip-address column use red text
4. -r, --relax, match any part of the interface name
5. -i, --ip, ignore interfaces whose IP is 0.0.0.0, blank, None, -, or n/a
6. --security-data, include VPN 0 TLOC fields and the unique set of negotiated inbound IPsec encryption algorithms
7. --port-status, include if-oper-status, if-admin-status, auto-negotiate, negotiated-duplex-mode, negotiated-port-speed, and speed-mbps columns
8. --cidr CIDR, only include interfaces whose ip-address falls within the specified IPv4 or IPv6 network (for example, 10.20.0.0/16)
note:
-c and -e cannot be used together. Without either option, output is saved as one formatted TXT file per host.
Interface TXT, CSV, Excel, and error reports are saved under output/reports/.
Excel highlighting does not mark RFC1918 private, loopback, link-local, reserved, or invalid addresses as public.
Excel output requires openpyxl from requirements.txt.
The SubnetMask column is enriched from /data/device/state/CEdgeInterface using system IP, VPN ID, and interface name. Controller masks are derived from CIDR-formatted ip-address values when available.
With --security-data, router VPN 0 interfaces are enriched from /device/omp/tlocs/advertised by matching the interface IP to tloc-private-ip. The report adds Encap, TLOC-Public-IP, Color, and NegotiatedEncrypt. NegotiatedEncrypt is the unique set of active /device/ipsec/inbound algorithms matched by local TLOC color and local destination IP (private or public). Advertised tloc-encrypt-type and tloc-auth-type values are intentionally omitted. These API calls and columns are skipped without the flag, and security collection is always skipped for vManage, vSmart, and Validator/vBond controllers.
Port status, administrative status, negotiation, duplex, and speed columns are omitted unless --port-status is used. These fields remain available as interactive filters even when their report columns are hidden.
The --cidr filter combines with the interactive filters: an interface must satisfy all selected filters. Membership is checked against the interface IP, including when the API returns an address with a prefix length. Missing, invalid, and unspecified addresses (0.0.0.0 or ::) are excluded. The CIDR must include a prefix; host bits are normalized (10.20.1.2/16 becomes 10.20.0.0/16). Invalid CIDRs are rejected before connecting to Manager.
If a GET request returns HTTP 401 during a long scan, the session automatically reauthenticates and retries the request once. PIN-enabled projects prompt for a fresh PIN; other projects reuse their configured keyring credential. Reauthentication activity is printed to the console.
examples:
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -c
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -e
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -e -i
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -e -i --security-data
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -e -i --port-status
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -e --cidr 10.20.0.0/16
   env-csdwanapi/bin/python ./get_interface_info.py -p project_name -c --cidr 2001:db8::/32


#--- db_backup ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. --timeout (not really used, this ssh timeout)
note: 
hard set timer for ssh in run_batch to support longer time to run backup cmd
these timers are not for sftp copy cmd
   initial_wait=5,      5 sec wait for banner message
   idle_quiet=180,      3 mins timeout if no output byte received
   per_cmd_timeout=600, 6 mins timeout per cmd
PIN is not supported yet, ssh (requires Py_ssh) and scp use the same credentail
   python get_db_backup.py -p project_name_admin


#--- wanif ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
note:
this gets the SPI remaining lifetime


#--- get_event ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. --hours, look back this many hours, default 24
3. --minutes, look back this many minutes, overrides --hours
4. --page-size, number of events to request, default 100
5. --all-event-types, print the full vManage event-type reference before the custom menu
6. --raw, print the full raw JSON for each returned event
7. --out, save event response JSON per host to output/hostname_event_type_xhrs_timestamp.json or output/hostname_event_type_xmins_timestamp.json
note:
normal run prompts for comma-separated system_ip(s) and then shows a custom event menu:
   bfd-state-change
   interface-state-change
   control-connection-state-change
example:
   env-csdwanapi/bin/python ./get_event.py -p project_name
   env-csdwanapi/bin/python ./get_event.py -p project_name --minutes 30
   env-csdwanapi/bin/python ./get_event.py -p project_name --raw
   env-csdwanapi/bin/python ./get_event.py -p project_name --out
saved JSON formats entry_time and statcycletime as readable time strings.


#--- get_stats_approute ---
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. --hours, look back this many hours, default 24
3. --minutes, look back this many minutes, overrides --hours
4. --detail, use detail tunnel stats instead of summary
5. --out, save CSV per local hostname to output/hostname_approute_stat.csv
note:
normal run prompts for comma-separated system IPs, or blank for all devices.
then prompts for comma-separated remote hostname filters; partial match is ok, blank for all.
minutes uses a between time filter because stats APIs do not support last_n_minutes.
default summary pulls app-route tunnel summary rows from:
   /statistics/approute/device/tunnel/summary
detail pulls app-route tunnel detail rows from:
   /statistics/approute/device/tunnels
example:
   env-csdwanapi/bin/python ./get_stats_approute.py -p project_name
   env-csdwanapi/bin/python ./get_stats_approute.py -p project_name --minutes 30
   env-csdwanapi/bin/python ./get_stats_approute.py -p project_name --detail
   env-csdwanapi/bin/python ./get_stats_approute.py -p project_name --detail --out


#-- speed_test --#
flags
1. -p project, default from DEFAULT_PROJECT in settings.json
2. -dubug, enable payload print out

### Custom output folders

Use `--out folder-name` with `get_bfd_session.py`, `get_bgp_routes.py`,
`get_omp_routes.py`, `get_ctl_cx.py`, `get_device_info.py`,
`get_device_runningconf.py`, `get_interface_info.py`, `get_interface_ip.py`,
`get_eigrp_routes.py`, `get_ios_runningconf.py`, `get_ipsec_pwk.py`, `get_wanif.py`,
`get_rendered_conf.py`, or `get_stats_approute.py`
to save results and error logs beneath `output/folder-name`:

```bash
python get_bfd_session.py -p project_name --out pre-change
python get_interface_info.py -p project_name -c --out pre-change
```

The folder is created automatically. Without `--out`, existing defaults remain:
`output/` for most scripts and `output/reports/` for device and interface info.
`get_device_runningconf.py` and `get_rendered_conf.py` retain their
`runningconf/` and `runningconf_archive/`
subfolders inside the selected output folder. Folder paths must be relative
and cannot contain `..`.

For `get_stats_approute.py`, omit `--out` for console-only output, use bare
`--out` to export CSVs into `output/`, or use `--out folder-name` to export
CSVs into `output/folder-name/`.

Use `python diff_output.py --out folder-name` to compare PRE/POST JSON snapshots
inside `output/folder-name/`. Diff reports are saved in the same folder, and
`--archive-pre` / `--archive-post` move selected snapshots into its `archive/`
subfolder. Without `--out`, `diff_output.py` continues to use `output/`.

### Extract fields from saved configurations

Run `python extract_config_fields.py` after collecting running configurations.
It reads files directly in `output/runningconf/` and writes
`output/reports/config_fields_<timestamp>.csv`. Each transport tunnel interface
gets a row with `hostname`, `interface`, `tunnel_group`, and `source_file`.
Interfaces without a configured group have a blank group cell. Multiple snapshots
are retained as separate rows, identified by source filename. Files without tunnel
interfaces are reported and skipped. Both IOS XE `sdwan` and vEdge `vpn 0`
configuration blocks are supported. Edit `CSV_FIELDS` to select exported record keys;
extract additional values in the parser when adding new fields.

```bash
python extract_config_fields.py
python extract_config_fields.py --input output/pre-change/runningconf --out pre-change
```

### Reuse authentication across scripts

Scripts that call `authenticate(project_config)` automatically reuse password-based
JWT or session-cookie authentication for up to **25 minutes from login**. The first
run prompts for the Okta PIN when required; subsequent runs validate the cached
session using `/dataservice/device` without prompting. Expired or rejected cached
credentials trigger a fresh login. Reuse does not extend the cache's original age.
JWT expiry, a shorter requested `jwt_duration`, and cookie expiry can shorten the
reuse window by preserving a five-minute expiry margin. PAT projects continue to
load their PAT from keyring as before.

Credentials are stored in `.auth_cache/` beside the scripts, separated by Manager,
keyring service, account, and PIN mode. The JSON files contain only authentication
headers, cookies, and timestamps—not passwords or PINs. Files are Git-ignored and
created with owner-only permissions on systems supporting POSIX permissions.
This is a local credential cache; do not share its files. JSON is used instead of
`.env` to retain cookie domains, paths, and expiry information.

Delete `.auth_cache/` to force a new login on the next run, or add
`"auth_cache": False` to a project's configuration to disable reuse for it.
