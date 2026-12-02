"""Base images in the lab-base pool: list, build and prune.

Every build creates a new volume <image>-<YYYYMMDDHHMM>.qcow2. The build records a
fingerprint of its inputs in .lab/images/<volume>.fingerprint.
"""

import hashlib
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import yaml

from .common import BASE_POOL, ROOT, STATE, VIRSH, VM_POOL, LabError, call, run, say, succeeds, virsh

RECORDS = STATE / "images"
LINUX_MANIFEST = ROOT / "images" / "linux.yml"
WINDOWS_MANIFEST = ROOT / "images" / "windows.yml"
WINDOWS_BUILD = ROOT / "scripts" / "image-build-windows.sh"
CREDENTIALS = ROOT / "inventory" / "group_vars" / "all" / "credentials.yml"
# Files of images/windows that a Windows build reads, in the order of the fingerprint.
WINDOWS_FILES = [
    "autounattend.xml",
    "disk-bios.xml",
    "disk-efi.xml",
    "unattend.xml",
    "first-logon.ps1",
    "baseline.reg",
    "tls13.reg",
]


def load_yaml(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def pool_volumes(pool):
    """Volume names of a libvirt pool."""
    lines = virsh("vol-list", "--pool", pool).splitlines()[2:]
    return [line.split()[0] for line in lines if line.strip()]


def newest(image, volumes=None):
    """Newest volume of an image in lab-base, or None when the image has no volume."""
    pattern = re.compile(rf"^{re.escape(image)}-[0-9]{{12}}\.qcow2$")
    volumes = pool_volumes(BASE_POOL) if volumes is None else volumes
    matches = sorted(name for name in volumes if pattern.match(name))
    return matches[-1] if matches else None


def firmware(image):
    """Firmware of an image from images/windows.yml; bios for an image that is not listed."""
    return load_yaml(WINDOWS_MANIFEST)["images"].get(image, {}).get("firmware", "bios")


def capacity_gib(volume):
    """Virtual size of a lab-base volume in GiB, rounded up."""
    info = virsh("vol-info", "--bytes", "--pool", BASE_POOL, volume)
    size = int(next(line.split()[1] for line in info.splitlines() if line.startswith("Capacity:")))
    return -(-size // 2**30)


def linux_fingerprint(entry):
    """Fingerprint of a Linux image: the download URL and the vendor hash."""
    return hashlib.sha256(f"{entry['url']}\n{entry['hash']}\n".encode()).hexdigest()


def windows_fingerprint(image, manifest):
    """Fingerprint of a Windows image: manifest entry, shared downloads, input files and credentials."""
    entry = [manifest["images"][image], manifest["virtio_win"], manifest["extras"]]
    digest = hashlib.sha256((json.dumps(entry, sort_keys=True) + "\n").encode())
    for path in [*(ROOT / "images" / "windows" / name for name in WINDOWS_FILES), CREDENTIALS]:
        digest.update(path.read_bytes())
    return digest.hexdigest()


def is_current(image, fingerprint):
    """True when the newest volume of the image was built from inputs with this fingerprint."""
    volume = newest(image)
    record = RECORDS / f"{volume}.fingerprint"
    return volume is not None and record.is_file() and record.read_text().strip() == fingerprint


def new_name(image):
    """New volume name, without .qcow2, for an image; fail when the name is taken."""
    name = f"{image}-{datetime.now():%Y%m%d%H%M}"
    if succeeds("vol-info", "--pool", BASE_POOL, f"{name}.qcow2"):
        raise LabError(
            f"{name}.qcow2 already exists in {BASE_POOL}. Volume names are timestamped to the minute, "
            "so wait a minute and try again."
        )
    return name


def upload(name, path, fingerprint):
    """Upload a qcow2 file as read-only volume <name>.qcow2 and record its fingerprint.

    A failed upload removes the partial volume.
    """
    info = json.loads(run(["qemu-img", "info", "--output=json", str(path)]))
    volume = f"{name}.qcow2"
    # libvirtd creates the file with mode 0444 and, running as root, still writes the upload into it.
    xml = (
        f"<volume><name>{volume}</name><capacity unit='bytes'>{info['virtual-size']}</capacity>"
        "<target><format type='qcow2'/><permissions><mode>0444</mode></permissions></target></volume>"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".xml") as handle:
        handle.write(xml)
        handle.flush()
        call([*VIRSH, "vol-create", BASE_POOL, handle.name])
    try:
        call([*VIRSH, "vol-upload", "--pool", BASE_POOL, volume, str(path)])
    except LabError as exc:
        virsh("vol-delete", "--pool", BASE_POOL, volume, check=False)
        raise LabError(f"The upload of {volume} failed, so the partial volume was removed.") from exc
    RECORDS.mkdir(parents=True, exist_ok=True)
    (RECORDS / f"{volume}.fingerprint").write_text(f"{fingerprint}\n")


def file_hash(path, algorithm):
    digest = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build_linux(image, entry, force):
    """Download a vendor cloud image, verify its hash and upload it."""
    fingerprint = linux_fingerprint(entry)
    if not force and is_current(image, fingerprint):
        say(f"{image}: already up to date ({newest(image)}). Use --force to build a new image.")
        return
    name = new_name(image)
    algorithm, want = entry["hash"].split(":", 1)
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / f"{name}.qcow2"
        say(f"{image}: downloading the image from {entry['url']}")
        curl = ["curl", "-fL", "--http1.1", "--retry", "3", "--retry-all-errors", "-sS"]
        call([*curl, "-o", str(path), entry["url"]])
        got = file_hash(path, algorithm)
        if got != want:
            raise LabError(f"{image}: {algorithm} checksum mismatch; expected {want} but got {got}")
        upload(name, path, fingerprint)
    say(f"{image}: uploaded {name}.qcow2 to {BASE_POOL}.")


def build_dir(image):
    """Work directory of a Windows build; BUILD_DIR and CACHE_DIR override the default."""
    if os.environ.get("BUILD_DIR"):
        return Path(os.environ["BUILD_DIR"])
    if os.environ.get("CACHE_DIR"):
        return Path(os.environ["CACHE_DIR"]) / "work" / image
    xdg = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return xdg / "kvm-lab" / "work" / image


def build_windows(image, manifest, force):
    """Install Windows from the evaluation ISO with scripts/image-build-windows.sh and upload the disk."""
    fingerprint = windows_fingerprint(image, manifest)
    if not force and is_current(image, fingerprint):
        say(f"{image}: already up to date ({newest(image)}). Use --force to build a new image.")
        return
    name = new_name(image)
    out = build_dir(image) / f"{name}.qcow2"
    try:
        call([str(WINDOWS_BUILD), image, str(out)])
        upload(name, out, fingerprint)
    finally:
        out.unlink(missing_ok=True)
    say(f"{image}: uploaded {name}.qcow2 to {BASE_POOL}.")


def build(names, force):
    """Build the named images, or every image of both manifests when no name is given."""
    linux = load_yaml(LINUX_MANIFEST)["images"]
    windows = load_yaml(WINDOWS_MANIFEST)
    known = [*linux, *windows["images"]]
    unknown = [name for name in names if name not in known]
    if unknown:
        raise LabError(f"Unknown image: {', '.join(unknown)}", code=2)
    for name in names or known:
        if name in linux:
            build_linux(name, linux[name], force)
        else:
            build_windows(name, windows, force)


def backing_files():
    """File names of the base images that the disks in lab-vms use."""
    names = set()
    for volume in pool_volumes(VM_POOL):
        path = ET.fromstring(virsh("vol-dumpxml", "--pool", VM_POOL, volume)).findtext("backingStore/path")
        if path:
            names.add(Path(path).name)
    return names


def prune_plan(volumes, backing):
    """(volume, newest volume of its image, kept) for every volume that a newer volume replaces."""
    images = sorted(name for name in volumes if re.search(r"-[0-9]+\.qcow2$", name))
    plan = []
    for name in images:
        prefix = name.rsplit("-", 1)[0]
        pattern = re.compile(rf"^{re.escape(prefix)}-[0-9]+\.qcow2$")
        latest = [other for other in images if pattern.match(other)][-1]
        if name != latest:
            plan.append((name, latest, name in backing))
    return plan


def prune(delete):
    """List, or delete, the old base images that no disk uses."""
    found = False
    for name, latest, kept in prune_plan(pool_volumes(BASE_POOL), backing_files()):
        if kept:
            say(f"Keeping {name} because a disk in {VM_POOL} uses it.")
            continue
        found = True
        if delete:
            call([*VIRSH, "vol-delete", "--pool", BASE_POOL, name])
            (RECORDS / f"{name}.fingerprint").unlink(missing_ok=True)
        else:
            say(f"Would delete {name} because the newest volume is {latest}.")
    if not found:
        say("Nothing to prune.")
    elif not delete:
        say("Run 'lab image prune --delete' to delete these volumes.")
