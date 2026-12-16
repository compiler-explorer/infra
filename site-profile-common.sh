#!/usr/bin/env bash
# Sourced by site-profileprod.sh and site-profilestaging.sh: the host setup every profile host needs,
# whichever environment it serves. Keep only real differences between the environments in their own scripts.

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
# Google Benchmark's timing loops apart. perf reads the event's id and format, tracefs's two header files and
# a few more root-only files (printk_formats, which holds kernel addresses, among them), and stores them in its
# data file. Rather than open tracefs up to the ce user, copy just the files perf needs into a tree of their
# own, which CE's perfTracefsPath property points perf at. perf records nothing for the files the copy leaves
# out, and needs only those it keeps to read the data back. The copy is made at every boot, so the event's id
# is always the running kernel's.
TRACEFS=/sys/kernel/tracing
CLOCK_EVENT=events/syscalls/sys_enter_clock_gettime
PERF_TRACEFS=/var/lib/ce-perf/tracefs
rm -rf "${PERF_TRACEFS}"
install -d -o root -g "${CE_USER}" -m 0750 "${PERF_TRACEFS}"
install -d -m 0755 "${PERF_TRACEFS}/events/ftrace" "${PERF_TRACEFS}/${CLOCK_EVENT}"
for file in events/header_page events/header_event "${CLOCK_EVENT}/id" "${CLOCK_EVENT}/format"; do
    install -m 0644 "${TRACEFS}/${file}" "${PERF_TRACEFS}/${file}"
done
# So an admin logged in as ubuntu can run it as the server would. ubuntu already has passwordless sudo,
# so this grants nothing new.
usermod -aG "${CE_USER}" ubuntu
