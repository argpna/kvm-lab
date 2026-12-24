# kvm-lab

Linux and Windows lab VMs on KVM and libvirt, configured by Ansible. OpenTofu creates each VM with
the `dmacvicar/libvirt` provider and keeps one state file per host. Each VM boots from a base image
stored in a libvirt pool.

## Requirements

- An x86_64 Linux host with a dnf or apt package manager (Fedora, Debian, Ubuntu).
- Hardware virtualization enabled, so that `/dev/kvm` exists.
- Python 3.

`lab host-setup` installs QEMU, libvirt, the libguestfs tools, OVMF (UEFI firmware), nftables, `jq`,
`virt-install`, `virt-manager`, and `virt-viewer`, creates the libvirt pools `lab-base` and
`lab-vms`, and installs OpenTofu in `/usr/local/bin/tofu`.

The lab commands that change libvirt networks also run `sudo`. Setting up passwordless `sudo` is
recommended.

## Get started

1. Create the virtual environment with `bootstrap/setup-host-venv.sh`, and activate the virtual
   environment with `source .venv/bin/activate`.
2. Install the host prerequisites with `lab host-setup`. Add `--check` to preview the changes, or
   add `--ask-become-pass` if `sudo` needs a password.
3. Build the base images with `lab image build [image-name]`.
4. Create the VMs with `lab up [vm-name]`.
5. Configure the VMs with `lab provision [vm-name]`.

## Usage

Run the commands through `lab` (`scripts/lab`), which is on the `PATH` once the virtual environment
is activated.

| Command | Description |
| --- | --- |
| `lab host-setup [args]` | Install and configure the host prerequisites. The command passes `args` to `ansible-playbook`. |
| `lab image build [--force] [name ...]` | Download the Linux images in `images/linux.yml` and build the Windows images in `images/windows.yml`. |
| `lab image list` | List the base images. |
| `lab image prune [--force]` | List the old base images that no VM disk uses and delete them after a prompt. With `--force`, the command deletes them without a prompt. |
| `lab up <limit>` | Create the VMs that do not exist, start the VMs that are shut off, and wait until the VMs accept connections. |
| `lab provision <limit> [args]` | Run `playbooks/main.yml`. The command passes `args` to `ansible-playbook`. |
| `lab run <playbook> <limit> [args]` | Run a playbook from `playbooks/`. The command passes `args` to `ansible-playbook`. |
| `lab stop [limit] [--force] [--timeout seconds]` | Shut the VMs down and wait up to the timeout, which is 120 seconds by default. With `--force`, the command powers off the VMs that still run after the timeout. |
| `lab destroy [limit] [--force]` | Delete the VMs, their snapshots and their state files. The command asks for confirmation unless `--force` is set. |
| `lab snapshot list [limit] [--json]` | List each snapshot of each VM with its kind (memory or disk) and creation time. |
| `lab snapshot create <limit> <name> [--offline] [--timeout seconds]` | Take a snapshot of each VM. A running VM is saved with its memory, and a shut off VM is saved without memory. With `--offline`, the command shuts the running VMs down, saves them without memory, and starts them again. |
| `lab snapshot revert <limit> <name>` | Restore the VMs to the snapshot, start the VMs that are shut off, wait until they accept connections, and set the clocks. |
| `lab snapshot delete <limit> <name>` | Delete the snapshot from the VMs that have it. |
| `lab status [limit] [--json]` | List the VMs with their state and snapshots. Without a limit, the command lists every lab VM, including VMs that the inventory no longer defines. |
| `lab hosts [--json]` | List the inventory hosts and groups. |

### Limits

A limit is an Ansible host pattern: a host, a group, `host1,host2`, or a wildcard pattern. Run
`lab hosts` to list the inventory hosts. `up`, `provision` and `run` require a limit. When the limit
is omitted, `stop` and `destroy` apply to every lab VM.

The lab commands run Ansible with the configuration and the collections of this repository, even
when the environment of the caller sets `ANSIBLE_CONFIG` or `ANSIBLE_COLLECTIONS_PATH`.

## Base images

A base image is a read-only qcow2 file named `<image>-<YYYYMMDDHHMM>.qcow2` in the `lab-base`
libvirt pool (`/var/lib/libvirt/images/lab-base`). The `image` key of a host selects the newest file
whose name starts with that image name. The VM disks and cloud-init seed ISOs are stored in the
`lab-vms` pool.

To build every image in the manifests, run `lab image build`. To build selected images, run
`lab image build ubuntu-22.04 windows-2022`, for example. The Linux images are the vendor cloud
images listed in `images/linux.yml`. The Windows images are installed from the Microsoft evaluation
ISOs listed in `images/windows.yml`. Each Windows Server version has an image with the Desktop
Experience, for example `windows-2022`, and a Server Core image, for example `windows-core-2022`.
A host selects the edition with its `image` key. To change the image of an existing VM, destroy the
VM and create it again.

After each build, the command saves a checksum of the inputs that the image was built from in
`.lab/images/`. For a Linux image, the checksum covers the download URL and hash in
`images/linux.yml`. For a Windows image, the checksum covers the entries in `images/windows.yml` and
the files in `images/windows/`. On the next run, the command skips an image when the checksum is
unchanged since the command built the newest file for that image. If the checksum has changed, or if
you pass `--force`, the command builds a new image file.

Run `lab image prune` to delete old images that no VM uses. The command lists them and asks for
confirmation before it deletes them, unless `--force` is set.

If you delete `.lab/images/`, the next `lab image build` rebuilds every image again. Downloads are
cached in `~/.cache/kvm-lab`.

## License

The base Windows roles are forked from jobrean93/ansible-windows. The project retains the original
MIT license, with copyright held by Jordan Borean, in the `LICENSE` file.
