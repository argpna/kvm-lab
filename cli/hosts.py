"""Inventory access: resolved host data, limit resolution and the existing lab VMs."""

import functools
import importlib.util

from .common import DOMAIN_PREFIX, ROOT, LabError, domain, run, virsh


@functools.cache
def load_inventory():
    """Resolved inventory in the Ansible JSON format of inventory/inventory.py --list."""
    spec = importlib.util.spec_from_file_location("lab_inventory", ROOT / "inventory" / "inventory.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        groups, hosts = module.build_resolved_inventory()
    except module.InventoryValidationError as exc:
        raise LabError(f"inventory/inventory.py validation error: {exc}") from exc
    return module.build_ansible_json(groups, hosts)


def hostvars(host):
    """Resolved variables of one inventory host."""
    return load_inventory()["_meta"]["hostvars"][host]


def parse_list_hosts(output):
    """Host names from the output of ansible --list-hosts, which starts with a header line."""
    return [line.strip() for line in output.splitlines()[1:] if line.strip()]


def resolve(limit):
    """Inventory hosts that match an Ansible limit pattern; fail when none match."""
    cmd = ["ansible", "all", "-i", "inventory/inventory.py", "-l", limit, "--list-hosts"]
    hosts = parse_list_hosts(run(cmd, check=False))
    if not hosts:
        raise LabError(f'No hosts match "{limit}". Run "lab hosts" to list hosts and groups.')
    return hosts


def existing_vms():
    """Inventory names of the lab VMs that libvirt defines."""
    names = virsh("list", "--all", "--name").split()
    return [name[len(DOMAIN_PREFIX):] for name in names if name.startswith(DOMAIN_PREFIX)]


def group_members(inventory, name):
    """Return the hosts of a group and of its child groups."""
    group = inventory.get(name, {})
    members = set(group.get("hosts", []))
    for child in group.get("children", []):
        members |= group_members(inventory, child)
    return members


def parse_snapshots(output):
    """Return the snapshots in the output of virsh snapshot-list with the creation time and a memory flag."""
    snapshots = []
    for line in output.splitlines()[2:]:
        fields = line.split()
        if fields:
            # The last column is the state of the VM at the snapshot; shutoff means a disk snapshot.
            created = " ".join(fields[1:-1])
            snapshots.append({"name": fields[0], "created": created, "memory": fields[-1] != "shutoff"})
    return snapshots


def vm_status(hosts):
    """Return the state and the snapshots of the VM of every host; a host without a VM is "not created"."""
    known = load_inventory()["_meta"]["hostvars"]
    report = []
    for host in hosts:
        state = virsh("domstate", domain(host), check=False).strip() or "not created"
        listing = "" if state == "not created" else virsh("snapshot-list", domain(host))
        snapshots = parse_snapshots(listing)
        report.append({"host": host, "state": state, "inventory": host in known, "snapshots": snapshots})
    return report
