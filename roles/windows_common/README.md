# Ansible windows_common role

## Overview

Provides shared helper tasks for Windows playbooks. The role includes local
Windows modules that resolve the connection adapter name from `ansible_host`,
keep DNS registration enabled only on the adapter, and remove unexpected A
records for the current hostname from the AD DNS zone while keeping the intended
lab IP.

`tasks/wait_for_domain_controller.yml` waits until the domain controller answers
directory queries and resolves its SRV record, and starts the Secondary Logon
service that runas become tasks on the domain controller use. The domain member
roles and the certificate plays include it before they use the domain, so that
they work right after a restore of the domain controller. It runs once per play,
delegated to `domain.controller_host`.

## Role modules

* `win_connection_adapter_info`: Finds enabled adapters assigned to an IP
  address.
* `win_dns_registration`: Enables DNS registration on the selected adapter and
  disables it on other non-loopback DNS client interfaces.
* `win_dns_host_record_cleanup`: Removes A records that do not match the
  expected host IP.

## Variables

### Mandatory variables

* `ansible_host`: Host IP address used to identify the connection adapter.
* `windows_common_connection_adapter_name`: Required by the DNS registration
  helper after the connection adapter has been resolved.
* `domain.name`: Required by the DNS cleanup helper.
* `domain.admin.upn`: Required by the DNS cleanup helper.
* `domain.admin.password`: Required by the DNS cleanup helper.
* `domain.controller_host`: Required by the domain controller wait helper.

## Example

```yml
- name: resolve the connection adapter
  hosts: windows
  gather_facts: false
  tasks:
    - name: find the adapter
      ansible.builtin.include_role:
        name: windows_common
        tasks_from: find_connection_adapter.yml

    - name: keep DNS registration only on the connection adapter
      ansible.builtin.include_role:
        name: windows_common
        tasks_from: configure_dns_registration.yml

    - name: remove unexpected DNS A records for the current hostname
      ansible.builtin.include_role:
        name: windows_common
        tasks_from: cleanup_host_dns_records.yml

    - name: wait until the domain controller answers
      ansible.builtin.include_role:
        name: windows_common
        tasks_from: wait_for_domain_controller.yml
```
