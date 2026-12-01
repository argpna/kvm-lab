"""VM lifecycle: create and destroy through OpenTofu, stop through virsh."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import yaml

from . import images
from .common import (
    BASE_POOL,
    ROOT,
    STATE,
    VIRSH,
    VM_POOL,
    LabError,
    call,
    domain,
    playbook,
    say,
    stream,
    succeeds,
    virsh,
)
from .hosts import hostvars

SSH_KEY = STATE / "ssh" / "id_ed25519"


def for_each(action, hosts, jobs):
    """Run an action on every host in parallel; fail after all hosts finish when any host failed."""
    failed = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {host: pool.submit(action, host) for host in hosts}
        for host, future in futures.items():
            try:
                future.result()
            except LabError as exc:
                if str(exc):
                    say(str(exc), err=True)
                failed.append(host)
    if failed:
        raise LabError(f"The command failed on {', '.join(failed)}.")


def ensure_key():
    """Create the SSH key that Linux guests authorize for the lab user."""
    if not SSH_KEY.is_file():
        SSH_KEY.parent.mkdir(parents=True, exist_ok=True)
        call(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "kvm-lab", "-f", str(SSH_KEY)])


def ensure_networks(hosts):
    """Create or update the libvirt networks that the hosts attach to."""
    names = sorted({network for host in hosts for network in hostvars(host)["attached_networks"]})
    playbook("libvirt-host-network.yml", "-e", json.dumps({"libvirt_host_network_names": names}))


def lab_user():
    with open(ROOT / "inventory" / "group_vars" / "all" / "credentials.yml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)["lab_user"]


def tofu(action, host):
    """Apply or destroy the OpenTofu configuration of one host with its own state file."""
    (STATE / "hosts").mkdir(parents=True, exist_ok=True)
    (STATE / "state").mkdir(parents=True, exist_ok=True)
    data = hostvars(host)
    host_file = STATE / "hosts" / f"{host}.json"
    host_file.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    image = data["image"]
    base = os.environ.get("LAB_BASE_VOLUME") or images.newest(image)
    if not base:
        raise LabError(
            f"The host {host} has no base image named '{image}-<date>.qcow2' in pool {BASE_POOL}. "
            "Build the image first."
        )
    variables = {
        "host_file": host_file,
        "base_volume": base,
        "firmware": images.firmware(image),
        "base_gib": images.capacity_gib(base),
        "repo_root": ROOT,
        "ssh_pubkey_file": f"{SSH_KEY}.pub",
        "lab_user": lab_user(),
        "base_pool": BASE_POOL,
        "vm_pool": VM_POOL,
    }
    args = ["-no-color", "-input=false", f"-state={host_files(host)[1]}"]
    for key, value in variables.items():
        args += ["-var", f"{key}={value}"]
    code = stream(["tofu", f"-chdir={ROOT / 'tofu'}", action, "-auto-approve", *args], f"{host}: ")
    if code != 0:
        raise LabError(f"{host}: tofu {action} failed with exit code {code}.")


def up(host):
    tofu("apply", host)


def destroy(host):
    """Delete the snapshots of the VM, then the VM, its disks, its host file and its state files."""
    if succeeds("dominfo", domain(host)):
        for snapshot in virsh("snapshot-list", domain(host), "--name").split():
            call([*VIRSH, "snapshot-delete", domain(host), snapshot])
    tofu("destroy", host)
    for path in host_files(host):
        path.unlink(missing_ok=True)


def host_files(host):
    """Return the host file and the OpenTofu state files that the lab keeps for a host."""
    state = STATE / "state" / f"{host}.tfstate"
    return [STATE / "hosts" / f"{host}.json", state, state.with_name(f"{state.name}.backup")]


def stop(host, timeout, force):
    """Shut the VM down and wait up to timeout seconds; power it off after that when force is set."""
    state = virsh("domstate", domain(host), check=False).strip()
    if not state:
        raise LabError(f"The host {host} has no domain named {domain(host)}.")
    if state == "shut off":
        say(f"{host} is already stopped.")
        return
    virsh("shutdown", domain(host))
    for _ in range(timeout):
        if virsh("domstate", domain(host)).strip() == "shut off":
            say(f"{host} has stopped.")
            return
        time.sleep(1)
    if force:
        virsh("destroy", domain(host))
        say(f"{host} was forced off after {timeout} seconds.")
        return
    raise LabError(f"{host} is still running after {timeout} seconds. Use --force to power it off.")
