"""Snapshots of lab VMs: with memory for a running VM, of the disk only for a shut off VM."""

from .common import VIRSH, LabError, call, domain, exec_playbook, playbook, say, succeeds, virsh, vm_state
from .hosts import resolve
from .vm import ensure_networks


def has_snapshot(host, name):
    return succeeds("snapshot-info", domain(host), name)


def resume_paused(hosts):
    for host in hosts:
        if vm_state(host) == "paused":
            virsh("resume", domain(host))


def start_stopped(hosts):
    """Start the VMs that are shut off, the domain controller before the others, and wait for them."""
    off = [host for host in hosts if vm_state(host) == "shut off"]
    if not off:
        return
    controllers = set(resolve("domain_controller"))
    first = [host for host in off if host in controllers]
    for group in (first, [host for host in off if host not in first]):
        if not group:
            continue
        for host in group:
            virsh("start", domain(host))
        playbook("lab-wait.yml", "-l", ",".join(group))


def create(hosts, name):
    """Snapshot every VM; suspend the running VMs for the snapshot and sync their clocks after it."""
    for host in hosts:
        if vm_state(host) not in ("running", "shut off"):
            raise LabError(f"{host} is neither running nor shut off.")
    running = [host for host in hosts if vm_state(host) == "running"]
    try:
        for host in running:
            virsh("suspend", domain(host))
        for host in hosts:
            call([*VIRSH, "snapshot-create-as", domain(host), name])
    finally:
        resume_paused(hosts)
    # Only the VMs that were suspended need their clocks set.
    if running:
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


def delete(hosts, name):
    """Delete the snapshot from the VMs that have it."""
    for host in hosts:
        if has_snapshot(host, name):
            call([*VIRSH, "snapshot-delete", domain(host), name])
        else:
            say(f"{host} has no snapshot named {name}.")
