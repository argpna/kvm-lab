"""Argument handling and dispatch of the lab commands."""

import os
import sys

from . import images, snapshot, vm
from .common import BASE_POOL, ROOT, LabError, exec_playbook, say, virsh
from .hosts import existing_vms, load_inventory, resolve

USAGE = """\
Usage: lab <command> [args]

  host-setup [args]           Install and configure the prerequisites on this machine
                              (packages, libvirt, pools, OpenTofu). Args go to ansible-playbook,
                              e.g. --check or --ask-become-pass.
  image build [--force] [name ...]
                              Download Linux images (images/linux.yml) and build Windows
                              images (images/windows.yml). By default all images are built;
                              images whose inputs are unchanged are skipped, and --force
                              builds a new image anyway (run this before "up").
  image list                  List base images in lab-base.
  up [limit]                  Create VMs and wait until they accept connections.
  provision [limit] [args]    Run playbooks/main.yml.
  stop [limit] [--force]      Shut the VMs down (--force powers them off).
  destroy [limit] [--force]   Delete the VMs, their disks and snapshots after a prompt
                              (--force skips the prompt).
  snapshot create <limit> <name>
                              Take a snapshot of each VM: with memory when the VM runs,
                              of the disk only when the VM is shut off.
  snapshot revert <limit> <name>
                              Restore the VMs to a snapshot, start the VMs that are shut off
                              (the domain controller first) and set the clocks.
  snapshot delete <limit> <name>
                              Delete a snapshot from the VMs that have it.
  status                      List lab VMs.
  hosts                       List inventory hosts (with their image) and groups.
  image prune [--delete]      List (or delete) old base images that no disk uses.

Environment: JOBS (VMs handled in parallel, default 4), STOP_TIMEOUT (seconds that stop waits
for a shutdown, default 120), LAB_BASE_POOL and LAB_VM_POOL (pool names).
"""


class UsageError(LabError):
    """Wrong arguments: print the usage and exit with code 2."""

    def __init__(self):
        super().__init__(USAGE.rstrip(), code=2)


def split_limit(args):
    """(limit or None, other args): the first argument is the limit unless it is an option."""
    if args and not args[0].startswith("-"):
        return args[0], args[1:]
    return None, args


def jobs():
    return int(os.environ.get("JOBS", "4"))


def cmd_host_setup(args):
    exec_playbook("host-setup.yml", *args)


def cmd_up(args):
    limit, rest = split_limit(args)
    if rest:
        raise UsageError()
    limit = limit or "all"
    hosts = resolve(limit)
    vm.ensure_key()
    vm.ensure_networks(hosts)
    vm.for_each(vm.up, hosts, jobs())
    exec_playbook("lab-ready.yml", "-l", limit)


def cmd_provision(args):
    limit, rest = split_limit(args)
    exec_playbook("main.yml", "-l", limit or "all", *rest)


def existing_limit(limit):
    """The limit, or every existing lab VM when no limit is given; None when no VM exists."""
    if limit:
        return limit
    names = existing_vms()
    if not names:
        say("No lab VMs exist.", err=True)
        return None
    return ",".join(names)


def force_flag(rest):
    if rest not in ([], ["--force"]):
        raise UsageError()
    return rest == ["--force"]


def cmd_stop(args):
    limit, rest = split_limit(args)
    force = force_flag(rest) or os.environ.get("FORCE") == "1"
    limit = existing_limit(limit)
    if limit is None:
        return
    timeout = int(os.environ.get("STOP_TIMEOUT", "120"))
    vm.for_each(lambda host: vm.stop(host, timeout, force), resolve(limit), jobs())


def cmd_destroy(args):
    limit, rest = split_limit(args)
    force = force_flag(rest)
    limit = existing_limit(limit)
    if limit is None:
        return
    hosts = resolve(limit)
    if not force:
        print(f"This will delete these VMs, their disks and snapshots: {' '.join(hosts)}")
        if input("Continue? [y/N] ").strip() not in ("y", "Y"):
            raise LabError("Cancelled.")
    vm.for_each(vm.destroy, hosts, jobs())


def cmd_snapshot(args):
    if len(args) != 3 or args[0] not in ("create", "revert", "delete"):
        raise UsageError()
    action, limit, name = args
    hosts = resolve(limit)
    if action == "create":
        snapshot.create(hosts, name)
    elif action == "revert":
        snapshot.revert(limit, hosts, name)
    else:
        snapshot.delete(hosts, name)


def cmd_status(args):
    if args:
        raise UsageError()
    for line in virsh("list", "--all").splitlines():
        if " Name " in line or "lab-" in line:
            print(line)


def cmd_hosts(args):
    if args:
        raise UsageError()
    inventory = load_inventory()
    print("Hosts (name, image):")
    for name, data in sorted(inventory["_meta"]["hostvars"].items()):
        print(f"  {name:28} {data.get('image', '')}")
    print("Groups:")
    for name, group in sorted(inventory.items()):
        if name not in ("_meta", "all") and group.get("hosts"):
            print(f"  {name:28} {len(group['hosts'])} hosts")


def cmd_image(args):
    action, rest = (args[0], args[1:]) if args else ("", [])
    if action == "list" and not rest:
        print(virsh("vol-list", "--pool", BASE_POOL), end="")
    elif action == "build":
        images.build([arg for arg in rest if arg != "--force"], "--force" in rest)
    elif action == "prune":
        images.prune(force_flag_delete(rest))
    else:
        raise UsageError()


def force_flag_delete(rest):
    if rest not in ([], ["--delete"]):
        raise UsageError()
    return rest == ["--delete"]


COMMANDS = {
    "host-setup": cmd_host_setup,
    "up": cmd_up,
    "provision": cmd_provision,
    "stop": cmd_stop,
    "destroy": cmd_destroy,
    "snapshot": cmd_snapshot,
    "status": cmd_status,
    "hosts": cmd_hosts,
    "image": cmd_image,
}


def main(argv=None):
    """Run one lab command from the repository root with the venv tools first on the PATH."""
    argv = sys.argv[1:] if argv is None else argv
    os.chdir(ROOT)
    os.environ["PATH"] = f"{ROOT / '.venv' / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"
    if argv and argv[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
        return 0
    try:
        if not argv or argv[0] not in COMMANDS:
            raise UsageError()
        COMMANDS[argv[0]](argv[1:])
    except LabError as exc:
        if str(exc):
            print(exc, file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        return 130
    return 0
