"""Snapshots of lab VMs: with memory for a running VM, of the disk only for a shut off VM."""

from .common import VIRSH, LabError, call, domain, exec_playbook, playbook, say, succeeds, virsh, vm_state
from .vm import ensure_networks, for_each, stop


def has_snapshot(host, name):
    return succeeds("snapshot-info", domain(host), name)


def resume_paused(hosts):
    for host in hosts:
        if vm_state(host) == "paused":
            virsh("resume", domain(host))


def start_stopped(hosts):
    """Start the VMs that are shut off and wait until they accept connections."""
    off = [host for host in hosts if vm_state(host) == "shut off"]
    if not off:
        return
    for host in off:
        virsh("start", domain(host))
    playbook("lab-ready.yml", "-l", ",".join(off))


def create(hosts, name, offline=False, timeout=120, jobs=4):
    """Snapshot every VM.

    Without offline, the running VMs are suspended for a memory snapshot and their clocks are
    synchronized after it. With offline, the running VMs are shut down within timeout seconds for a
    disk snapshot and started again after it.
    """
    for host in hosts:
        if vm_state(host) not in ("running", "shut off"):
            raise LabError(f"{host} is neither running nor shut off.")
    running = [host for host in hosts if vm_state(host) == "running"]
    if offline:
        for_each(lambda host: stop(host, timeout, False), running, jobs)
    suspended = [] if offline else running
    try:
        for host in suspended:
            virsh("suspend", domain(host))
        for host in hosts:
            call([*VIRSH, "snapshot-create-as", domain(host), name])
    finally:
        resume_paused(hosts)
    if offline:
        start_stopped(running)
    elif running:
        # Only the VMs that were suspended need their clocks set.
        exec_playbook("lab-clock.yml", "-l", ",".join(running))


def revert(limit, hosts, name):
    """Restore every VM to the snapshot, start the VMs that are shut off and sync the clocks."""
    for host in hosts:
        if not has_snapshot(host, name):
            raise LabError(f"{host} has no snapshot named {name}.")
    ensure_networks(hosts)
    for host in hosts:
        if vm_state(host) != "shut off":
            virsh("destroy", domain(host))
    for host in hosts:
        call([*VIRSH, "snapshot-revert", domain(host), name])
    resume_paused(hosts)
    start_stopped(hosts)
    exec_playbook("lab-clock.yml", "-l", limit)


def group_snapshots(report):
    """Group the snapshots of a vm_status report by name and kind, with the hosts that have each one.

    The creation time of a group is the earliest creation time of its snapshots.
    """
    groups = {}
    for item in report:
        for snap in item["snapshots"]:
            empty = {"name": snap["name"], "memory": snap["memory"], "created": snap["created"], "hosts": []}
            group = groups.setdefault((snap["name"], snap["memory"]), empty)
            group["created"] = min(group["created"], snap["created"])
            group["hosts"].append(item["host"])
    return sorted(groups.values(), key=lambda group: (group["created"], group["name"]))


def delete(hosts, name):
    """Delete the snapshot from the VMs that have it."""
    for host in hosts:
        if has_snapshot(host, name):
            call([*VIRSH, "snapshot-delete", domain(host), name])
        else:
            say(f"{host} has no snapshot named {name}.")
