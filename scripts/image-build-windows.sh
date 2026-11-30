#!/usr/bin/env bash
# Install a Windows base image from the Microsoft evaluation ISO and upload it to lab-base.
# Usage: scripts/image-build-windows.sh [--force] <image> (an entry from images/windows.yml, for example windows-2022)
# The build is skipped while the newest volume of the image was built from the same inputs (manifest entry,
# files in images/windows, credentials). --force builds a new volume anyway; use it after changing this script.
# The VM account is lab_user with lab_password from inventory/group_vars/all/credentials.yml.
# Downloads are cached in CACHE_DIR (default ~/.cache/kvm-lab), work files go to BUILD_DIR
# (default CACHE_DIR/work/<image>). The install runs in QEMU without a network and is stopped after
# INSTALL_TIMEOUT seconds (default 3600). Needs KVM, qemu-system-x86_64, qemu-img, genisoimage,
# libguestfs-tools (virt-customize, virt-ls, virt-win-reg), OVMF for efi images, and virsh.
set -euo pipefail

force=0
if [ "${1:-}" = --force ]; then
    force=1
    shift
fi
image=${1:?usage: image-build-windows.sh [--force] <image> (see images/windows.yml)}
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=scripts/image-lib.sh
. "$root/scripts/image-lib.sh"
manifest=$root/images/windows.yml
creds=$root/inventory/group_vars/all/credentials.yml
cache=${CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/kvm-lab}
build=${BUILD_DIR:-$cache/work/$image}
export LIBGUESTFS_BACKEND=direct

# Print the value at a dotted path of a yaml file.
yget() {
    python3 -I -c '
import sys, yaml
d = yaml.safe_load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    d = d[k]
print(d)' "$1" "$2"
}

# Download url to dest unless dest already matches sha256, then verify it.
fetch() {
    local url=$1 sha=$2 dest=$3
    if [ -f "$dest" ] && [ "$(sha256sum "$dest" | cut -d' ' -f1)" = "$sha" ]; then
        return
    fi
    curl -fL -C - -o "$dest.part" "$url"
    if [ "$(sha256sum "$dest.part" | cut -d' ' -f1)" != "$sha" ]; then
        echo "The sha256 of $url does not match the pin in images/windows.yml; the file is kept as $dest.part" >&2
        exit 1
    fi
    mv "$dest.part" "$dest"
}

yget "$manifest" "images.$image.url" >/dev/null || { echo "Unknown image $image (see images/windows.yml)" >&2; exit 2; }
for tool in qemu-system-x86_64 qemu-img genisoimage virt-customize virt-ls virt-win-reg virsh; do
    command -v "$tool" >/dev/null || { echo "Required tool not found: $tool" >&2; exit 1; }
done

fingerprint=$(
    {
        python3 -I -c '
import json, sys, yaml
d = yaml.safe_load(open(sys.argv[1]))
print(json.dumps([d["images"][sys.argv[2]], d["virtio_win"], d["extras"]], sort_keys=True))' "$manifest" "$image"
        cat "$root"/images/windows/{autounattend.xml,disk-bios.xml,disk-efi.xml} \
            "$root"/images/windows/{unattend.xml,first-logon.ps1,baseline.reg,tls13.reg} "$creds"
    } | sha256sum | cut -d' ' -f1
)
if [ "$force" = 0 ] && image_is_current "$image" "$fingerprint"; then
    echo "$image: already up to date; the newest build is $(image_newest "$image"). Use --force to build a new image."
    exit 0
fi
name=$(image_new_name "$image")

mkdir -p "$cache" "$build"
iso_sha=$(yget "$manifest" "images.$image.sha256")
# The Desktop Experience and Server Core images of a Windows version share one download.
iso=$cache/${image/-core/}-eval.iso
firmware=$(yget "$manifest" "images.$image.firmware")
virtio=$cache/virtio-win-$(yget "$manifest" virtio_win.sha256 | cut -c1-12).iso
pwsh_msi=$cache/$(basename "$(yget "$manifest" extras.powershell.url)")
pester_ver=$(yget "$manifest" extras.pester.version)
pester_pkg=$cache/Pester.$pester_ver.nupkg

fetch "$(yget "$manifest" "images.$image.url")" "$iso_sha" "$iso"
fetch "$(yget "$manifest" virtio_win.url)" "$(yget "$manifest" virtio_win.sha256)" "$virtio"
fetch "$(yget "$manifest" extras.powershell.url)" "$(yget "$manifest" extras.powershell.sha256)" "$pwsh_msi"
fetch "$(yget "$manifest" extras.pester.url)" "$(yget "$manifest" extras.pester.sha256)" "$pester_pkg"

stage=$build/stage
disk=$build/$name.qcow2
out=$build/$name.final.qcow2
# The stage directory holds the lab password; always remove it with the temporary disks.
answer=$build/answer
vars=$build/$name.vars.fd
monitor=$build/monitor.sock
trap 'command rm -rf -- "$stage" "$disk" "$out" "$answer" "$answer.iso" "$vars" "$monitor"' EXIT
rm -rf "$stage" "$answer"
mkdir -p "$stage" "$answer"
python3 -I - "$root/images/windows/unattend.xml" "$creds" "$stage/unattend.xml" "$pester_pkg" "$pester_ver" "$stage" <<'PY'
import sys, zipfile
from xml.sax.saxutils import escape
import yaml
unattend, creds, out, pester_pkg, pester_ver, stage = sys.argv[1:]
c = yaml.safe_load(open(creds))
text = open(unattend).read()
text = text.replace("@LAB_USER@", escape(c["lab_user"])).replace("@LAB_PASSWORD@", escape(c["lab_password"]))
open(out, "w").write(text)
# A nupkg is a zip; the module is the folder content without the packaging files.
skip = ("[Content_Types].xml", "_rels/", "package/")
with zipfile.ZipFile(pester_pkg) as z:
    for m in z.infolist():
        if m.filename.startswith(skip) or m.filename.endswith(".nuspec"):
            continue
        z.extract(m, f"{stage}/pester/{pester_ver}")
PY
cp "$root/images/windows/first-logon.ps1" "$stage/first-logon.ps1"
cp "$pwsh_msi" "$stage/pwsh.msi"

python3 -I - "$root/images/windows" "$firmware" "$(yget "$manifest" "images.$image.edition")" "$answer" <<'PY'
import pathlib, sys
from xml.sax.saxutils import escape
source, firmware, edition, answer = sys.argv[1:]
source = pathlib.Path(source)
text = (source / "autounattend.xml").read_text()
text = text.replace("@DISK_CONFIGURATION@", (source / f"disk-{firmware}.xml").read_text().strip())
# Windows is installed to the partition that disk-<firmware>.xml formats as C:.
text = text.replace("@PARTITION@", {"bios": "1", "efi": "3"}[firmware]).replace("@EDITION@", escape(edition))
(pathlib.Path(answer) / "Autounattend.xml").write_text(text)
PY
genisoimage -quiet -J -r -o "$answer.iso" "$answer"

qemu=(qemu-system-x86_64 -name "build-$image" -machine "pc,accel=kvm" -cpu host -smp 4 -m 4096
    -drive "file=$disk,format=qcow2,if=none,id=system,discard=unmap"
    -device "ide-hd,drive=system,bus=ide.0,unit=0,bootindex=0"
    -drive "file=$iso,format=raw,if=none,id=setup,media=cdrom,readonly=on"
    -device "ide-cd,drive=setup,bus=ide.1,unit=0,bootindex=1"
    -drive "file=$answer.iso,format=raw,if=none,id=answer,media=cdrom,readonly=on"
    -device "ide-cd,drive=answer,bus=ide.1,unit=1"
    -nic none -display none -monitor "unix:$monitor,server,nowait")
if [ "$firmware" = efi ]; then
    ovmf=
    for file in /usr/share/{edk2/ovmf,OVMF}/OVMF_CODE{,_4M}.fd; do
        if [ -f "$file" ]; then
            ovmf=$file
            break
        fi
    done
    [ -n "$ovmf" ] || { echo "No OVMF firmware was found. Run 'lab host-setup'." >&2; exit 1; }
    cp "${ovmf/_CODE/_VARS}" "$vars"
    qemu+=(-drive "if=pflash,format=raw,readonly=on,file=$ovmf" -drive "if=pflash,format=raw,file=$vars")
fi

echo "Installing $image from $iso"
qemu-img create -q -f qcow2 "$disk" "$(yget "$manifest" "images.$image.disk_gb")G"
if [ "$firmware" = efi ]; then
    # The UEFI boot loader of the ISO waits a few seconds for a key press before it starts Setup.
    python3 -I - "$monitor" <<'PY' &
import socket, sys, time
for _ in range(20):
    time.sleep(1)
    try:
        with socket.socket(socket.AF_UNIX) as monitor:
            monitor.connect(sys.argv[1])
            monitor.sendall(b"sendkey ret\n")
            time.sleep(0.2)
    except OSError:
        pass
PY
fi
timeout --foreground "${INSTALL_TIMEOUT:-3600}" "${qemu[@]}" || { echo "QEMU failed, or the install did not finish within the time limit." >&2; exit 1; }
# QEMU also exits when the guest shuts down for another reason, so check the result of sysprep.
virt-ls -a "$disk" /Windows/System32/Sysprep | grep -x Sysprep_succeeded.tag >/dev/null ||
    { echo "The guest shut down without a successful sysprep." >&2; exit 1; }

modules="/Program Files/WindowsPowerShell/Modules/Pester"
# The answer file of the install must not stay in the image.
virt-customize -a "$disk" \
    --delete /Windows/Panther/unattend.xml \
    --inject-virtio-win "$virtio" \
    --mkdir /Windows/Setup/Scripts \
    --copy-in "$stage/first-logon.ps1:/Windows/Setup/Scripts" \
    --copy-in "$stage/pwsh.msi:/Windows/Setup/Scripts" \
    --mkdir /Windows/Panther/Unattend \
    --copy-in "$stage/unattend.xml:/Windows/Panther/Unattend" \
    --mkdir "$modules" \
    --copy-in "$stage/pester/$pester_ver:$modules" \
    --delete "$modules/3.4.0"
virt-win-reg --merge "$disk" "$root/images/windows/baseline.reg"
if [ "$(yget "$manifest" "images.$image.tls13")" = True ]; then
    virt-win-reg --merge "$disk" "$root/images/windows/tls13.reg"
fi

qemu-img convert -c -O qcow2 "$disk" "$out"
image_upload "$name" "$out" "$fingerprint"
echo "Uploaded $name.qcow2 to lab-base."
echo "To make the qcow2 read-only, run: sudo chmod 0444 /var/lib/libvirt/images/lab-base/$name.qcow2"
