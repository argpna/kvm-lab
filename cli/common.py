"""Paths, process helpers and the error type shared by the lab commands."""

import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".lab"
VIRSH = ["virsh", "-c", "qemu:///system"]
BASE_POOL = os.environ.get("LAB_BASE_POOL", "lab-base")
VM_POOL = os.environ.get("LAB_VM_POOL", "lab-vms")
DOMAIN_PREFIX = "lab-"

_print_lock = threading.Lock()


class LabError(Exception):
    """Ends a command with a message on stderr and an exit code. An empty message prints nothing."""

    def __init__(self, message="", code=1):
        super().__init__(message)
        self.code = code


def say(text, err=False):
    """Print a line without interleaving it with the output of other threads."""
    with _print_lock:
        print(text, file=sys.stderr if err else sys.stdout, flush=True)


def confirm(question):
    """Ask a yes or no question on the terminal; anything other than y or Y, or no input, means no."""
    try:
        return input(f"{question} [y/N] ").strip() in ("y", "Y")
    except EOFError:
        return False


def run(cmd, check=True):
    """Run a command and return its standard output."""
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise LabError(f"{' '.join(cmd[:3])} failed: {detail}")
    return proc.stdout


def call(cmd):
    """Run a command with its output on the terminal; fail with its exit code."""
    sys.stdout.flush()
    code = subprocess.run(cmd, check=False).returncode
    if code != 0:
        raise LabError(code=code)


def stream(cmd, prefix):
    """Run a command, print each output line with a prefix, and return the exit code."""
    popen = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True}
    with subprocess.Popen(cmd, **popen) as proc:
        for line in proc.stdout:
            say(f"{prefix}{line.rstrip()}")
        return proc.wait()


def virsh(*args, check=True):
    """Run virsh against the system libvirt and return its standard output."""
    return run([*VIRSH, *args], check=check)


def succeeds(*args):
    """True when the virsh command exits with code 0."""
    return subprocess.run([*VIRSH, *args], capture_output=True, check=False).returncode == 0


def domain(host):
    """Libvirt domain name of an inventory host."""
    return f"{DOMAIN_PREFIX}{host}"


def vm_state(host):
    """State of the VM as virsh domstate reports it, for example running or shut off."""
    return virsh("domstate", domain(host)).strip()


def playbook(name, *args):
    """Run a playbook from playbooks/ and fail when it fails."""
    call(["ansible-playbook", f"playbooks/{name}", *args])


def exec_playbook(name, *args):
    """Replace this process with ansible-playbook running a playbook from playbooks/."""
    sys.stdout.flush()
    os.execvp("ansible-playbook", ["ansible-playbook", f"playbooks/{name}", *args])
