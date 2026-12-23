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
# So an admin logged in as ubuntu can run it as the server would. ubuntu already has passwordless sudo,
# so this grants nothing new.
usermod -aG "${CE_USER}" ubuntu
