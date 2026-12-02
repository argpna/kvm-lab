"""Unit tests for the lab command line; libvirt, OpenTofu and Ansible are replaced by fakes."""

import contextlib
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import hosts, images, main, snapshot, vm
from cli.common import LabError


class FakeLab:
    """VM states and the virsh, call and playbook invocations of one test."""

    def __init__(self, states):
        self.states = dict(states)
        self.log = []

    def state(self, host):
        return self.states[host]

    def virsh(self, *args, check=True):
        action, name = args[0], args[1].removeprefix("lab-")
        self.log.append((action, name))
        new = {"suspend": "paused", "resume": "running", "start": "running", "destroy": "shut off"}
        if action in new:
            self.states[name] = new[action]
        return ""

    def call(self, cmd):
        self.log.append((cmd[3], cmd[4].removeprefix("lab-")))

    def playbook(self, name, *args):
        self.log.append((name, args[-1]))

    def stop(self, host, timeout, force):
        self.log.append(("stop", host))
        self.states[host] = "shut off"

    def patch(self, module):
        """Patch the virsh helpers that a cli module imported."""
        stack = contextlib.ExitStack()
        for attr, fake in (("virsh", self.virsh), ("vm_state", self.state), ("call", self.call),
                           ("playbook", self.playbook), ("exec_playbook", self.playbook),
                           ("stop", self.stop)):
            if hasattr(module, attr):
                stack.enter_context(mock.patch.object(module, attr, fake))
        return stack


class TestHosts(unittest.TestCase):
    def test_parse_list_hosts(self):
        output = "  hosts (2):\n    domain-con-01\n    win-cluster-n01\n"
        self.assertEqual(hosts.parse_list_hosts(output), ["domain-con-01", "win-cluster-n01"])

    def test_parse_list_hosts_without_match(self):
        self.assertEqual(hosts.parse_list_hosts("  hosts (0):\n"), [])

    def test_group_members_include_child_groups(self):
        inventory = {
            "windows": {"children": ["domain_controller", "members"]},
            "domain_controller": {"hosts": ["dc"]},
            "members": {"hosts": ["n1", "n2"]},
        }
        self.assertEqual(hosts.group_members(inventory, "windows"), {"dc", "n1", "n2"})
        self.assertEqual(hosts.group_members(inventory, "missing"), set())

    def test_parse_snapshots_flags_memory(self):
        output = (
            " Name   Creation Time               State\n"
            "---------------------------------------------\n"
            " base   2026-12-01 03:49:11 +0000   shutoff\n"
            " suite  2026-12-01 03:51:24 +0000   paused\n"
        )
        expected = [
            {"name": "base", "created": "2026-12-01 03:49:11 +0000", "memory": False},
            {"name": "suite", "created": "2026-12-01 03:51:24 +0000", "memory": True},
        ]
        self.assertEqual(hosts.parse_snapshots(output), expected)


class TestImages(unittest.TestCase):
    VOLUMES = [
        "windows-2022-202611181740.qcow2",
        "windows-2022-202611301555.qcow2",
        "windows-core-2022-202611301601.qcow2",
        "windows-2022-scratch.qcow2",
    ]

    def test_newest_matches_the_image_name_only(self):
        self.assertEqual(images.newest("windows-2022", self.VOLUMES), "windows-2022-202611301555.qcow2")
        core = images.newest("windows-core-2022", self.VOLUMES)
        self.assertEqual(core, "windows-core-2022-202611301601.qcow2")
        self.assertIsNone(images.newest("windows-2019", self.VOLUMES))

    def test_linux_fingerprint_hashes_url_and_hash_lines(self):
        entry = {"url": "https://example.com/a.img", "hash": "sha256:abc"}
        expected = hashlib.sha256(b"https://example.com/a.img\nsha256:abc\n").hexdigest()
        self.assertEqual(images.linux_fingerprint(entry), expected)

    def test_prune_plan_keeps_newest_and_used_volumes(self):
        volumes = [f"a-2026{month}010000.qcow2" for month in ("01", "02", "03")] + ["b-202601010000.qcow2"]
        plan = images.prune_plan(volumes, {"a-202602010000.qcow2"})
        self.assertEqual(
            plan,
            [
                ("a-202601010000.qcow2", "a-202603010000.qcow2", False),
                ("a-202602010000.qcow2", "a-202603010000.qcow2", True),
            ],
        )


class TestSnapshot(unittest.TestCase):
    def test_create_suspends_running_vms_only(self):
        lab = FakeLab({"n1": "running", "n2": "shut off"})
        with lab.patch(snapshot):
            snapshot.create(["n1", "n2"], "base")
        self.assertEqual(
            lab.log,
            [
                ("suspend", "n1"),
                ("snapshot-create-as", "n1"),
                ("snapshot-create-as", "n2"),
                ("resume", "n1"),
                ("lab-clock.yml", "n1"),
            ],
        )

    def test_create_of_shut_off_vms_skips_the_clock(self):
        lab = FakeLab({"n1": "shut off"})
        with lab.patch(snapshot):
            snapshot.create(["n1"], "base")
        self.assertEqual(lab.log, [("snapshot-create-as", "n1")])

    def test_create_resumes_after_a_failure(self):
        lab = FakeLab({"n1": "running"})

        def fail(cmd):
            raise LabError(code=1)

        with lab.patch(snapshot), mock.patch.object(snapshot, "call", fail):
            with self.assertRaises(LabError):
                snapshot.create(["n1"], "base")
        self.assertEqual(lab.states["n1"], "running")

    def test_create_rejects_a_paused_vm(self):
        lab = FakeLab({"n1": "paused"})
        with lab.patch(snapshot), self.assertRaises(LabError):
            snapshot.create(["n1"], "base")
        self.assertEqual(lab.log, [])

    def test_create_offline_stops_and_starts_the_running_vms(self):
        lab = FakeLab({"n1": "running", "n2": "shut off"})
        with lab.patch(snapshot):
            snapshot.create(["n1", "n2"], "base", offline=True)
        expected = [
            ("stop", "n1"),
            ("snapshot-create-as", "n1"),
            ("snapshot-create-as", "n2"),
            ("start", "n1"),
            ("lab-ready.yml", "n1"),
        ]
        self.assertEqual(lab.log, expected)

    def test_start_stopped_starts_all_shut_off_vms_together(self):
        lab = FakeLab({"dc": "shut off", "n1": "shut off", "n2": "running"})
        with lab.patch(snapshot):
            snapshot.start_stopped(["n1", "dc", "n2"])
        self.assertEqual(lab.log, [("start", "n1"), ("start", "dc"), ("lab-ready.yml", "n1,dc")])


class TestVm(unittest.TestCase):
    def test_stop_forces_off_after_the_timeout(self):
        lab = FakeLab({"n1": "running"})
        with mock.patch.object(vm, "virsh", lambda *args, check=True: "running" if args[0] == "domstate"
                               else lab.virsh(*args)):
            with contextlib.redirect_stdout(io.StringIO()):
                vm.stop("n1", 0, True)
        self.assertEqual(lab.log, [("shutdown", "n1"), ("destroy", "n1")])

    def test_stop_fails_after_the_timeout_without_force(self):
        def virsh(*args, check=True):
            return "running" if args[0] == "domstate" else ""

        with mock.patch.object(vm, "virsh", virsh):
            with self.assertRaises(LabError):
                vm.stop("n1", 0, False)

    def test_destroy_removes_the_host_and_state_files(self):
        with tempfile.TemporaryDirectory() as state:
            state = Path(state)
            (state / "hosts").mkdir()
            (state / "state").mkdir()
            names = ("hosts/n1.json", "state/n1.tfstate", "state/n1.tfstate.backup")
            files = [state / name for name in names]
            for path in files:
                path.write_text("{}")
            with mock.patch.object(vm, "STATE", state), mock.patch.object(vm, "tofu"), \
                    mock.patch.object(vm, "succeeds", return_value=False):
                vm.destroy("n1")
            self.assertEqual([path for path in files if path.exists()], [])

    def test_for_each_runs_every_host_and_names_the_failures(self):
        done = []

        def action(host):
            done.append(host)
            if host == "bad":
                raise LabError("bad failed")

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(LabError, "bad"):
                vm.for_each(action, ["a", "bad", "c"], 2)
        self.assertEqual(sorted(done), ["a", "bad", "c"])


class TestSnapshotGroups(unittest.TestCase):
    def test_group_snapshots_by_name_and_kind(self):
        def snap(name, created, memory):
            return {"name": name, "created": created, "memory": memory}

        report = [
            {"host": "dc", "snapshots": [snap("base", "2026-12-01 03:49:11 +0000", False)]},
            {"host": "n1", "snapshots": [snap("base", "2026-12-01 03:48:02 +0000", False),
                                         snap("suite", "2026-12-01 04:10:00 +0000", True)]},
            {"host": "n2", "snapshots": [snap("base", "2026-12-01 03:50:40 +0000", True)]},
            {"host": "n3", "snapshots": []},
        ]
        groups = snapshot.group_snapshots(report)
        summary = [(group["name"], group["memory"], group["created"], group["hosts"]) for group in groups]
        self.assertEqual(summary, [
            ("base", False, "2026-12-01 03:48:02 +0000", ["dc", "n1"]),
            ("base", True, "2026-12-01 03:50:40 +0000", ["n2"]),
            ("suite", True, "2026-12-01 04:10:00 +0000", ["n1"]),
        ])


class TestMain(unittest.TestCase):
    def run_main(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main.main(list(argv))

    def test_usage_errors(self):
        for argv in ([], ["bogus"], ["snapshot", "create", "x"], ["snapshot", "copy", "x", "y"],
                     ["image", "prune", "--delete"], ["stop", "x", "--now"], ["up", "a", "b"], ["up"],
                     ["provision", "--tags", "x"], ["run", "no-such-playbook.yml", "all"],
                     ["run", "lab-ready.yml"], ["stop", "x", "--timeout", "soon"],
                     ["snapshot", "revert", "x", "y", "--offline"], ["status", "x", "--yaml"],
                     ["snapshot", "list", "x", "--yaml"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_main(*argv), 2)

    def test_image_prune_deletes_after_confirmation_or_with_force(self):
        candidates = [("a-202601010000.qcow2", "a-202603010000.qcow2")]
        cases = ((["--force"], None, True), ([], "y", True), ([], "n", False), ([], EOFError, False))
        for argv, answer, deleted in cases:
            with self.subTest(argv=argv, answer=answer), \
                    mock.patch.object(images, "prune_candidates", return_value=candidates), \
                    mock.patch.object(images, "delete_volumes") as delete, \
                    mock.patch("builtins.input", side_effect=[answer]) as ask:
                code = self.run_main("image", "prune", *argv)
                self.assertEqual(code, 0 if deleted else 1)
                self.assertEqual(delete.called, deleted)
                self.assertEqual(ask.called, not argv)

    def test_image_prune_without_candidates_does_not_ask(self):
        with mock.patch.object(images, "prune_candidates", return_value=[]), \
                mock.patch.object(images, "delete_volumes") as delete, mock.patch("builtins.input") as ask:
            self.assertEqual(self.run_main("image", "prune"), 0)
        self.assertFalse(delete.called or ask.called)

    def test_help(self):
        self.assertEqual(self.run_main("help"), 0)

    def test_run_with_localhost_passes_no_limit(self):
        with mock.patch.object(main, "exec_playbook") as run:
            self.run_main("run", "libvirt-host-network.yml", "localhost", "--check")
            run.assert_called_once_with("libvirt-host-network.yml", "--check")
            run.reset_mock()
            self.run_main("run", "lab-ready.yml", "n1", "--check")
            run.assert_called_once_with("lab-ready.yml", "-l", "n1", "--check")

    def test_parse_options(self):
        options = main.parse_options(["--timeout", "5", "--force"], ("--force",), ("--timeout",))
        self.assertEqual(options, {"--timeout": "5", "--force": True})
        for args in (["--force", "--force"], ["--timeout"], ["--other"]):
            with self.subTest(args=args), self.assertRaises(LabError):
                main.parse_options(args, ("--force",), ("--timeout",))

    def test_split_limit(self):
        self.assertEqual(main.split_limit(["n1", "--force"]), ("n1", ["--force"]))
        self.assertEqual(main.split_limit(["--tags", "x"]), (None, ["--tags", "x"]))
        self.assertEqual(main.split_limit([]), (None, []))


if __name__ == "__main__":
    unittest.main()
