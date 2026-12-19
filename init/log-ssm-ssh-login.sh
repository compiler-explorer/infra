#!/bin/bash
# pam_exec hook (sshd session stack, run as root): for an ssh login that arrives over Session
# Manager, log the SSM session that carried it. sshd only sees 127.0.0.1 for those, but the
# session worker on the other end of the connection has the session id, which starts with the
# IAM user name and matches StartSession in CloudTrail.

[[ "${PAM_TYPE:-}" == open_session ]] || exit 0
[[ "${PAM_RHOST:-}" == 127.0.0.1 || "${PAM_RHOST:-}" == ::1 ]] || exit 0

# The sshd processes above us hold this login's connection to port 22.
pids=()
pid=$PPID
while [[ "${pid}" -gt 1 ]]; do
    pids+=("${pid}")
    pid=$(awk '/^PPid:/ {print $2}' "/proc/${pid}/status" 2>/dev/null) || break
    [[ -n "${pid}" ]] || break
done

found=0
for pid in "${pids[@]}"; do
    # Established connections on :22 owned by this sshd process; field 4 is the peer address.
    while read -r peer_port; do
        # The process on the client end of that connection is the SSM session worker.
        worker=$(ss -Htnp state established "( sport = :${peer_port} )" | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
        [[ -n "${worker}" ]] || continue
        worker_cmd=$(tr '\0' ' ' <"/proc/${worker}/cmdline")
        logger -p auth.info -t ce-ssm-login \
            "ssh login for ${PAM_USER:-?} from 127.0.0.1 port ${peer_port}: ${worker_cmd% }"
        found=1
    done < <(ss -Htnp state established '( sport = :22 )' | grep "pid=${pid}," | awk '{print $4}' | sed 's/.*://')
    [[ "${found}" -eq 1 ]] && break
done

if [[ "${found}" -eq 0 ]]; then
    logger -p auth.warning -t ce-ssm-login "ssh login for ${PAM_USER:-?} from ${PAM_RHOST}: no SSM session worker found"
fi
exit 0
