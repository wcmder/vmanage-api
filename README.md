#--- new env ---
1. build a env in the code dir
   python3 -m venv env-* (note: evn-*/ dir is not tracked in git)
   source env-*/bin/activate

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


#-- keyring (Mac and Win) --
1. setup kerying secret in command line - set password
   python3 -c 'import keyring; keyring.set_password("service_name", "user_name", "password")'
   python3 -c 'import keyring; svc='svc_name'; user="xxx"; pwd="xxx"; keyring.set_password(svc, 'username', user); keyring.set_password(svc, 'password', pwd)''


#--- diff_output ---
flags for all
1. -ap archive pre
2. -ao archive post
3. -S --no-skip ignore the DROP_KEYS list during diff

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
flags
1. -p project, default to dos
2. -m count the occurrence of same BFD IP
3. -r restricted, only output the bfd peers with all the system-ip during input if such


#--- ctl cx ---
flags
1. -p project, default to dos
2. -c skip system ip prompt, directly pull controllers
note:  
grep syntax to find interested public or private ip from remote color -
   grep -E "Public IP: 158\.63\.4\.(34|50).*Remote Color: public" some_control_connects.json


#--- bgp_routes ---
flags
1. -p project, default to dos
2. -l local route, exclue omp to bgp redistribtued


#--- omp_routes ---
flags
1. -p project, default to dos


#--- interface_ip ---
flags
1. -p project, default to dos


#--- confgrp_data ---
flags
1. -p project, default to dos
2. -a archive, move csv to archive folder


#--- device_info ---
flags
1. -p project, default to dos


#--- interface_info ---
flags
1. -p project, default to dos
2. -c csv, save to one csv file 
3. -r relax, match any part of the interface name
4. -i ip, ignore any with ip that is 0.0.0.0 or None or n/a


#--- db_backup ---
flags
1. -p project, default to dos
2. --timeout (not really used, this ssh timeout)
note: 
hard set timer for ssh in run_batch to support longer time to run backup cmd
these timers are not for sftp copy cmd
   initial_wait=5,      5 sec wait for banner message
   idle_quiet=180,      3 mins timeout if no output byte received
   per_cmd_timeout=600, 6 mins timeout per cmd
PIN is not supported -
   python get_db_backup.py -p dos_admin


#--- wanif ---
flags
1. -p project, default to dos
note:
this gets the SPI remaining lifetime


#--- get_event ---
flags
1. -p project, default to dos
2. --hours, look back this many hours, default 24
3. --page-size, number of events to request, default 100
4. --all-event-types, print the full vManage event-type reference before the custom menu
5. --raw, print the full raw JSON for each returned event
6. --current-fib, after FIB events, fetch current FIB table for the selected device
7. --vpn-id, VPN/VRF ID for --current-fib
8. --prefix, prefix filter for --current-fib
9. --fib-limit, maximum current FIB rows to print, default 50
note:
normal run prompts for system_ip and then shows a custom FIB-focused event menu:
   fib-update
   fib-updates
   route-install-fail
example:
   env-csdwanapi/bin/python ./get_event.py -p dos
   env-csdwanapi/bin/python ./get_event.py -p dos --raw
   env-csdwanapi/bin/python ./get_event.py -p dos --current-fib --vpn-id 10 --prefix 0.0.0.0/0
FIB events only report update time and do not include the changed route prefix/detail.
Use --current-fib to pull current FIB state from /dataservice/device/ip/fib.


#-- speed_test --#
flags
1. -p project, default to dos
2. -dubug, enable payload print out
