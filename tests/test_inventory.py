"""Unit tests for inventory/inventory.py with small inventories in a temporary directory."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("lab_inventory", ROOT / "inventory" / "inventory.py")
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)

NETWORKS = {"networks": {"lab-main": {"cidr": "192.168.100.0/24"}, "mssql-main": {"cidr": "192.168.131.0/24"}}}


class InventoryCase(unittest.TestCase):
    """Write hosts.yml and group_vars files to a temporary directory and resolve them."""

    def resolve(self, hosts, group_vars=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "group_vars" / "all").mkdir(parents=True)
            (root / "hosts.yml").write_text(yaml.safe_dump(hosts))
            (root / "group_vars" / "all" / "network.yml").write_text(yaml.safe_dump(NETWORKS))
            for name, data in (group_vars or {}).items():
                (root / "group_vars" / f"{name}.yml").write_text(yaml.safe_dump(data))
            paths = {
                "INVENTORY_PATH": root / "hosts.yml",
                "INVENTORY_D_PATH": root / "hosts.d",
                "GROUP_VARS_DIR": root / "group_vars",
                "GROUP_VARS_ALL": root / "group_vars" / "all",
            }
            with mock.patch.multiple(inventory, **paths):
                groups, hosts = inventory.build_resolved_inventory()
                return inventory.build_ansible_json(groups, hosts)


def os_groups(**children):
    """An inventory with linux and windows groups that hold the given child groups."""
    return {"all": {"children": {"linux": {"children": {}}, "windows": {"children": {}}, **children}}}


class TestShortFormat(InventoryCase):
    def test_short_host_gets_interface_address_mac_and_os(self):
        tree = os_groups(sql={"hosts": {"win2022-sql2022": {"image": "windows-core-2022", "network": "mssql-main",
                                                            "ip": "192.168.131.131"}}})
        result = self.resolve(tree)
        host = result["_meta"]["hostvars"]["win2022-sql2022"]
        self.assertEqual(host["ansible_host"], "192.168.131.131")
        self.assertEqual(host["mac"], "02:56:c0:a8:83:83")
        self.assertEqual(host["os"], "windows")
        self.assertEqual(host["attached_networks"], ["mssql-main"])
        self.assertEqual(host["interfaces"]["declared"][0]["role"], None)
        self.assertIn("win2022-sql2022", result["windows"]["hosts"])

    def test_explicit_mac_and_os_are_kept(self):
        tree = os_groups(sql={"hosts": {"h1": {"image": "custom", "os": "linux", "network": "mssql-main",
                                               "ip": "192.168.131.5", "mac": "02:00:00:00:00:01"}}})
        host = self.resolve(tree)["_meta"]["hostvars"]["h1"]
        self.assertEqual((host["mac"], host["os"]), ("02:00:00:00:00:01", "linux"))

    def test_os_group_vars_apply_to_a_short_host(self):
        tree = os_groups(sql={"hosts": {"r9": {"image": "rocky-9", "network": "mssql-main", "ip": "192.168.131.9"}}})
        host = self.resolve(tree, {"linux": {"ansible_connection": "ssh"}})["_meta"]["hostvars"]["r9"]
        self.assertEqual(host["ansible_connection"], "ssh")

    def test_host_already_below_its_os_group_is_not_listed_again(self):
        tree = {"all": {"children": {"linux": {"children": {"sql": {"hosts": {
            "u22": {"image": "ubuntu-22.04", "network": "mssql-main", "ip": "192.168.131.22"}}}}}}}}
        result = self.resolve(tree)
        self.assertEqual(result["linux"]["hosts"], [])
        self.assertEqual(result["sql"]["hosts"], ["u22"])

    def test_short_format_errors(self):
        cases = {
            "both formats": {"image": "x", "network": "mssql-main", "ip": "192.168.131.1",
                             "network_interfaces": [{"name": "a", "network": "mssql-main", "ip": "192.168.131.1"}]},
            "missing network": {"image": "x", "ip": "192.168.131.1"},
            "bad address": {"image": "x", "network": "mssql-main", "ip": "192.168.131.300"},
            "unknown network": {"image": "x", "network": "nowhere", "ip": "192.168.131.1"},
        }
        for label, host in cases.items():
            with self.subTest(label), self.assertRaises(inventory.InventoryValidationError):
                self.resolve(os_groups(sql={"hosts": {"h1": host}}))


class TestLongFormat(InventoryCase):
    @staticmethod
    def long_host(role="management", **extra):
        interface = {"name": "mgmt", "network": "lab-main", "ip": "192.168.100.10"}
        if role:
            interface["role"] = role
        return {"os": "windows", "image": "windows-core-2022", "ansible_host": "192.168.100.10",
                "network_interfaces": [interface], **extra}

    def test_interface_mac_is_derived_unless_set(self):
        host = self.long_host()
        host["network_interfaces"].append({"name": "data", "network": "mssql-main", "ip": "192.168.131.10",
                                           "mac": "02:00:00:00:00:01"})
        resolved = self.resolve(os_groups(dc={"hosts": {"dc1": host}}))["_meta"]["hostvars"]["dc1"]
        macs = [interface["mac"] for interface in resolved["interfaces"]["declared"]]
        self.assertEqual(macs, ["02:56:c0:a8:64:0a", "02:00:00:00:00:01"])
        self.assertEqual(resolved["mac"], "02:56:c0:a8:64:0a")

    def test_interface_role_is_optional_and_free_form(self):
        for role in (None, "storage"):
            with self.subTest(role=role):
                tree = os_groups(dc={"hosts": {"dc1": self.long_host(role)}})
                host = self.resolve(tree)["_meta"]["hostvars"]["dc1"]
                self.assertEqual(host["interfaces"]["declared"][0]["role"], role)

    def test_a_group_does_not_add_host_rules(self):
        # The rules for control_node, domain_controller and the mssql groups moved to the playbooks.
        tree = os_groups(domain_controller={"hosts": {"dc1": self.long_host(None)}},
                         mssql_manage_targets={"members": ["dc1"]})
        self.assertIn("dc1", self.resolve(tree)["_meta"]["hostvars"])

    def test_two_management_interfaces_fail(self):
        host = self.long_host()
        host["network_interfaces"].append({"name": "m2", "network": "mssql-main", "ip": "192.168.131.10",
                                           "role": "management"})
        with self.assertRaises(inventory.InventoryValidationError):
            self.resolve(os_groups(dc={"hosts": {"dc1": host}}))

    def test_ansible_host_must_match_an_interface(self):
        with self.assertRaises(inventory.InventoryValidationError):
            self.resolve(os_groups(dc={"hosts": {"dc1": self.long_host(ansible_host="192.168.100.99")}}))


class TestGroups(InventoryCase):
    def test_host_vars_override_group_vars_and_group_vars_merge(self):
        tree = os_groups(sql={"vars": {"provider_options": {"cpus": 2}},
                              "hosts": {"h1": {"image": "rocky-9", "network": "mssql-main", "ip": "192.168.131.9",
                                               "provider_options": {"memory_mb": 1024}}}})
        group_vars = {"linux": {"provider_options": {"cpus": 1, "disk_gb": 30}}}
        host = self.resolve(tree, group_vars)["_meta"]["hostvars"]["h1"]
        self.assertEqual(host["provider_options"]["cpus"], 2)
        self.assertEqual(host["provider_options"]["memory_mb"], 1024)
        self.assertEqual(host["provider_options"]["disk_gb"], 30)

    def test_members_must_name_defined_hosts(self):
        with self.assertRaises(inventory.InventoryValidationError):
            self.resolve(os_groups(targets={"members": ["nowhere"]}))

    def test_duplicate_host_definitions_fail(self):
        host = {"image": "rocky-9", "network": "mssql-main", "ip": "192.168.131.9"}
        with self.assertRaises(inventory.InventoryValidationError):
            self.resolve(os_groups(a={"hosts": {"h1": host}}, b={"hosts": {"h1": host}}))


if __name__ == "__main__":
    unittest.main()
