"""Argument handling and dispatch of the lab commands."""

import json
import os
import sys

from . import images, snapshot, vm
from .common import BASE_POOL, ROOT, LabError, confirm, exec_playbook, say, virsh
from .hosts import existing_vms, group_members, load_inventory, resolve, vm_status

USAGE = """\
Usage: lab <command> [args]

  host-setup [args]           Install and configure the prerequisites on this machine
                              (packages, libvirt, pools, OpenTofu). Args are passed to
                              ansible-playbook, e.g. --check or --ask-become-pass.
  image build [--force] [name ...]
                              Download Linux images (images/linux.yml) and build Windows
                              images (images/windows.yml). By default all images are built;
                              images whose inputs are unchanged are skipped, and --force
                              builds a new image anyway (run this before "up").
  image list                  List base images in lab-base.
  image prune [--force]       Delete the old base images that no disk uses after a prompt
                              (--force skips the prompt).
  up <limit>                  Create the VMs that do not exist, start the VMs that are shut off,
                              and wait until all of them accept connections.
  provision <limit> [args]    Run playbooks/main.yml. Args are passed to ansible-playbook.
  run <playbook> <limit> [args]
                              Run a playbook from playbooks/. Args are passed to ansible-playbook.
  stop [limit] [--force] [--timeout seconds]
                              Shut the VMs down and wait up to the timeout (default 120 seconds).
                              With --force, power off the VMs that still run after the timeout.
  destroy [limit] [--force]   Delete the VMs, their disks, snapshots and state files after a
                              prompt (--force skips the prompt).
  snapshot list [limit] [--json]
                              List each snapshot of each VM with its kind (memory or disk) and
                              creation time, by default for every lab VM.
  snapshot create <limit> <name> [--offline] [--timeout seconds]
                              Take a snapshot of each VM: with memory when the VM runs, of the
                              disk only when the VM is shut off. With --offline, shut the running
                              VMs down for a disk snapshot and start them again after it.
  snapshot revert <limit> <name>
                              Restore the VMs to a snapshot, start the VMs that are shut off,
                              wait until they accept connections and set the clocks.
  snapshot delete <limit> <name>
                              Delete a snapshot from the VMs that have it.
  status [limit] [--json]     List the VMs with their state and snapshots, by default every lab
                              VM, including VMs that the inventory no longer defines.
  hosts [--json]              List inventory hosts (with their image) and groups.

A limit is an Ansible host pattern. Without a limit, stop and destroy apply to every lab VM.

Environment: JOBS (VMs handled in parallel, default 4), LAB_BASE_POOL and LAB_VM_POOL (pool names).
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


def parse_options(args, flags=(), valued=()):
    """Return a dict of the options in args; flags are True when present, valued options hold a string."""
    options = {}
    rest = list(args)
    while rest:
        option = rest.pop(0)
        if option in flags and option not in options:
            options[option] = True
        elif option in valued and option not in options and rest:
            options[option] = rest.pop(0)
        else:
            raise UsageError()
    return options


def required_limit(args, command):
    """(limit, other args) for a command that requires a limit."""
    limit, rest = split_limit(args)
    if limit is None:
        message = f'lab {command} requires a limit, a host or group name. Run "lab hosts" to list them.'
        raise LabError(message, 2)
    return limit, rest


def jobs():
    return int(os.environ.get("JOBS", "4"))


def timeout(options):
    """Seconds from --timeout, or 120."""
    value = options.get("--timeout", "120")
    if not value.isdigit():
        raise UsageError()
    return int(value)


def cmd_host_setup(args):
    exec_playbook("host-setup.yml", *args)


def cmd_up(args):
    limit, rest = required_limit(args, "up")
    if rest:
        raise UsageError()
    hosts = resolve(limit)
    vm.ensure_key()
    vm.ensure_networks(hosts)
    vm.for_each(vm.up, hosts, jobs())
    exec_playbook("lab-ready.yml", "-l", limit)


def cmd_provision(args):
    limit, rest = required_limit(args, "provision")
    exec_playbook("main.yml", "-l", limit, *rest)


def cmd_run(args):
    if not args or "/" in args[0] or not (ROOT / "playbooks" / args[0]).is_file():
        raise LabError(f"lab run requires the file name of a playbook in {ROOT / 'playbooks'}.", 2)
    limit, rest = required_limit(args[1:], "run")
    exec_playbook(args[0], *([] if limit == "localhost" else ["-l", limit]), *rest)


def existing_limit(limit):
    """The limit, or every existing lab VM when no limit is given; None when no VM exists."""
    if limit:
        return limit
    names = existing_vms()
    if not names:
        say("No lab VMs exist.", err=True)
        return None
    return ",".join(names)


def cmd_stop(args):
    limit, rest = split_limit(args)
    options = parse_options(rest, flags=("--force",), valued=("--timeout",))
    seconds = timeout(options)
    limit = existing_limit(limit)
    if limit is None:
        return
    force = options.get("--force", False)
    vm.for_each(lambda host: vm.stop(host, seconds, force), resolve(limit), jobs())


def cmd_destroy(args):
    limit, rest = split_limit(args)
    force = parse_options(rest, flags=("--force",)).get("--force", False)
    limit = existing_limit(limit)
    if limit is None:
        return
    hosts = resolve(limit)
    if not force:
        print(f"This will delete these VMs, their disks and snapshots: {' '.join(hosts)}")
        if not confirm("Continue?"):
            raise LabError("Cancelled.")
    vm.for_each(vm.destroy, hosts, jobs())


def snapshot_list(args):
    """Print one row per VM and snapshot for the VMs in the limit, or for every lab VM."""
    limit, rest = split_limit(args)
    as_json = parse_options(rest, flags=("--json",)).get("--json", False)
    rows = snapshot.snapshot_rows(vm_status(resolve(limit) if limit else existing_vms()))
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("No snapshots exist.")
        return
    host_width = max(len(row["host"]) for row in rows) + 2
    name_width = max(len(row["name"]) for row in rows) + 2
    print(f"{'host'.ljust(host_width)}{'snapshot'.ljust(name_width)}{'kind'.ljust(8)}created")
    for row in rows:
        kind = "memory" if row["memory"] else "disk"
        name = row["name"].ljust(name_width)
        print(f"{row['host'].ljust(host_width)}{name}{kind.ljust(8)}{row['created']}")


def cmd_snapshot(args):
    if args and args[0] == "list":
        snapshot_list(args[1:])
        return
    if len(args) < 3 or args[0] not in ("create", "revert", "delete") or args[1].startswith("-"):
        raise UsageError()
    action, limit, name, rest = args[0], args[1], args[2], args[3:]
    if action == "create":
        options = parse_options(rest, flags=("--offline",), valued=("--timeout",))
        offline = options.get("--offline", False)
        snapshot.create(resolve(limit), name, offline, timeout(options), jobs())
        return
    parse_options(rest)
    if action == "revert":
        snapshot.revert(limit, resolve(limit), name)
    else:
        snapshot.delete(resolve(limit), name)


def cmd_status(args):
    limit, rest = split_limit(args)
    as_json = parse_options(rest, flags=("--json",)).get("--json", False)
    report = vm_status(resolve(limit) if limit else existing_vms())
    if as_json:
        print(json.dumps(report, indent=2))
        return
    if not report:
        print("No lab VMs exist.")
        return
    width = max(len(item["host"]) for item in report) + 2
    print(f"{'host'.ljust(width)}{'state'.ljust(13)}snapshots")
    for item in report:
        names = [f"{snap['name']} ({'memory' if snap['memory'] else 'disk'})" for snap in item["snapshots"]]
        note = "" if item["inventory"] else "  (not in the inventory)"
        print(f"{item['host'].ljust(width)}{item['state'].ljust(13)}{', '.join(names) or '-'}{note}")


def cmd_hosts(args):
    as_json = parse_options(args, flags=("--json",)).get("--json", False)
    inventory = load_inventory()
    hostvars = inventory["_meta"]["hostvars"]
    names = sorted(name for name in inventory if name not in ("_meta", "all"))
    groups = {name: sorted(group_members(inventory, name)) for name in names}
    if as_json:
        # Empty groups stay in the JSON output, so that a consumer can tell them from unknown names.
        hosts = {name: {"image": data.get("image"), "os": data.get("os")} for name, data in hostvars.items()}
        print(json.dumps({"hosts": hosts, "groups": groups}, indent=2, sort_keys=True))
        return
    groups = {name: members for name, members in groups.items() if members}
    print("Hosts (name, image):")
    for name, data in sorted(hostvars.items()):
        print(f"  {name:28} {data.get('image', '')}")
    print("Groups:")
    for name, members in groups.items():
        print(f"  {name:28} {len(members)} hosts")


def image_prune(force):
    """Delete the old base images that no disk uses, after a prompt unless force is set."""
    candidates = images.prune_candidates()
    if not candidates:
        say("Nothing to prune.")
        return
    for name, latest in candidates:
        print(f"{name} is replaced by {latest}.")
    if not force and not confirm("Delete these base images?"):
        raise LabError("Cancelled.")
    images.delete_volumes([name for name, _ in candidates])


def cmd_image(args):
    action, rest = (args[0], args[1:]) if args else ("", [])
    if action == "list" and not rest:
        print(virsh("vol-list", "--pool", BASE_POOL), end="")
    elif action == "build":
        images.build([arg for arg in rest if arg != "--force"], "--force" in rest)
    elif action == "prune":
        image_prune(parse_options(rest, flags=("--force",)).get("--force", False))
    else:
        raise UsageError()


COMMANDS = {
    "host-setup": cmd_host_setup,
    "up": cmd_up,
    "provision": cmd_provision,
    "run": cmd_run,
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
    # Ansible uses the configuration and the collections of the lab, whatever the caller has set.
    os.environ["ANSIBLE_CONFIG"] = str(ROOT / "ansible.cfg")
    os.environ["ANSIBLE_COLLECTIONS_PATH"] = str(ROOT / ".ansible" / "collections")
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
