#!/usr/bin/env bash
# Sourced when running in profilestaging mode
export BRANCH=profilestaging
export NODE_ENV=production
export CE_PROP_ENV="${CE_PROP_ENV} --env ${BRANCH} --debug"

# Profile hosts run perf with CAP_PERFMON outside nsjail, so kernel.perf_event_paranoid stays at 4 and
# nothing inside the jail can open a counter. CAP_PERFMON lets whatever runs as CE_USER watch every
# process on the machine, root's included (their user stacks and registers too), which is why only
# these single-job hosts get this copy. Use it only for `perf record`: reading the resulting data does
# not need the capability. It goes on the local disk, since /opt is EFS shared with every node, and
# outside every nsjail mount.
install -d -o root -g "${CE_USER}" -m 0750 /var/lib/ce-perf
install -o root -g "${CE_USER}" -m 0750 "/usr/lib/linux-tools/$(uname -r)/perf" /var/lib/ce-perf/perf
setcap cap_perfmon+ep /var/lib/ce-perf/perf
# CE's hardware counters (perfCounters) count the syscalls:sys_enter_clock_gettime tracepoint to tell
# Google Benchmark's timing loops apart, and perf can only open it if CE_USER can read the event's id and
# format and tracefs's two header files, which are all root-only. Give the group just those files, and make
# the directories on the way traversable and listable. Don't change the group of a directory: tracefs then
# shows every file under it, the trace buffer included, as that group.
TRACEFS=/sys/kernel/tracing
CLOCK_EVENT="${TRACEFS}/events/syscalls/sys_enter_clock_gettime"
chmod o+rx "${TRACEFS}" "${TRACEFS}/events" "${TRACEFS}/events/syscalls" "${CLOCK_EVENT}"
chgrp "${CE_USER}" "${TRACEFS}/events/header_page" "${TRACEFS}/events/header_event" "${CLOCK_EVENT}/id" "${CLOCK_EVENT}/format"
chmod g+r "${TRACEFS}/events/header_page" "${TRACEFS}/events/header_event" "${CLOCK_EVENT}/id" "${CLOCK_EVENT}/format"
# So an admin logged in as ubuntu can run it as the server would. ubuntu already has passwordless sudo,
# so this grants nothing new.
usermod -aG "${CE_USER}" ubuntu
