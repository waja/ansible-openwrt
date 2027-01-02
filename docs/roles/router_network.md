# Network role

The `router_network` role configures the device, protocol, and IPv4
addressing of explicitly listed OpenWrt network interface sections. It can
also enable or disable the IPv4 DHCP server for each listed interface, and
create, update, or remove bridges and 802.1Q VLAN devices. Unlisted interfaces and devices are
left untouched.

**Caution:** Interface changes can interrupt connectivity. Make sure you
have a recovery path before applying changes to a remote router.

## Run the role

The standard playbook runs this role in a separate play before OpenWrt
initialization and the other configuration roles:

```bash
ansible-playbook -i inventory.ini playbooks/site.yml \
  --limit router1 --tags router_network
```

## Interface addressing

| Variable | Default | Purpose |
| --- | --- | --- |
| `router_network_interface_mode` | `dhcp` | Protocol of listed interfaces without their own `proto`: `dhcp` or `static` |
| `router_network_interfaces` | `{}` | Mapping of interface section names to settings |
| `router_network_devices` | `[]` | Bridges and 802.1Q VLAN devices, see [below](#bridges-and-8021q-vlan-devices) |
| `router_network_interfaces_names` | not set | Optional list of physical interface MAC-to-name mappings |

The default empty mapping makes no interface changes. Only list interfaces
that this role should manage. IPv6 configuration is outside this role's
scope.

### Interface settings

| Key | Purpose |
| --- | --- |
| `proto` | `dhcp`, `static`, or `none`; defaults to `router_network_interface_mode` |
| `device` | Device of the interface, see [below](#bind-interfaces-to-devices) |
| `ipaddr`, `netmask` | IPv4 address and netmask, required with `static` |
| `gateway`, `dns` | Optional IPv4 gateway and list of DNS servers with `static` |
| `dhcp.enabled` | [IPv4 DHCP server](#configure-the-ipv4-dhcp-server) for this interface |

Use `proto` to combine protocols on one router. `none` leaves the interface
without an address, for example on an access point that only bridges this
network. The role then removes the address, netmask, gateway, and DNS options
of the interface.

### Bind interfaces to devices

Set `device` to a bridge, a VLAN device, or a physical port:

```yaml
---
router_network_devices:
  - name: br-guest
    type: bridge
    ports:
      - lan3
      - wan.80
  - name: wan.80
    type: 8021q
    ifname: wan
    vid: 80
router_network_interfaces:
  guest:
    device: br-guest
    proto: static
    ipaddr: 192.0.2.129
    netmask: 255.255.255.128
  wan:
    device: wan
    proto: dhcp
  iot:
    device: wan.90
    proto: none
```

- An interface with `device` is created if it does not exist. Without
  `device`, the interface must already exist, and its device stays untouched.
- Binding removes the options `ifname` and `type` of the interface, because
  OpenWrt ignores `device` on an interface with the legacy `type: bridge`.
- A name such as `wan.90` without its own entry in `router_network_devices`
  is VLAN 90 on `wan`. The role rejects it if another device already uses
  this parent and VLAN ID.
- The role does not check whether a physical device exists. An interface
  whose device is missing stays down.
- Interfaces are never removed. Delete the section on the router if you no
  longer need it.
- A new interface does not belong to a firewall zone. Add it to one with the
  [firewall role](router_firewall.md).

**Caution:** If you manage the router through an interface, a wrong `device`
or `proto` for it can lock you out.

### Obtain address, route, and DNS through DHCP

For example, configure the `wan` interface as a DHCP client:

```yaml
---
router_network_interface_mode: dhcp
router_network_interfaces:
  wan: {}
```

In DHCP mode, the role sets `proto=dhcp`, enables peer-provided DNS,
and removes static address, netmask, gateway, and DNS options for each
listed interface. The DHCP server must provide a default route and DNS
information for those to become available.

### Configure a static interface

Each static interface needs an IPv4 address and netmask. Gateway and DNS
are optional:

```yaml
---
router_network_interface_mode: static
router_network_interfaces:
  lan:
    ipaddr: 192.0.2.1
    netmask: 255.255.255.0
    gateway: 192.0.2.254
    dns:
      - 192.0.2.53
      - 192.0.2.54
```

Static mode disables peer-provided DNS and configures the supplied
gateway and DNS servers. Omit `gateway` to remove a configured gateway,
and omit `dns` to remove configured DNS servers. Addresses are validated
as IPv4 values, and the netmask must be contiguous.

Interface and device changes are committed through one UCI transaction and
notify the network reload handler.

## Configure the IPv4 DHCP server

DHCP server status is an optional `dhcp` subkey of each interface in
`router_network_interfaces`. This is independent of whether the router's
own interface acts as a DHCP client.

For example, enable IPv4 DHCP on LAN and disable it on the guest network:

```yaml
---
router_network_interface_mode: static
router_network_interfaces:
  lan:
    ipaddr: 192.0.2.1
    netmask: 255.255.255.0
    dhcp:
      enabled: true
  guest:
    ipaddr: 192.0.20.1
    netmask: 255.255.255.0
    dhcp:
      enabled: false
```

The role sets `dhcp.<interface>.ignore=0` when `enabled: true` and
`ignore=1` when `enabled: false`. Omit the `dhcp` subkey to leave
that interface's DHCP section and all its settings untouched. Interfaces
omitted from `router_network_interfaces` are also left untouched. The DHCP
section of the interface must already exist in `/etc/config/dhcp`; the role
does not create it, not even for an interface that it creates.

This controls IPv4 DHCP only; it does not configure DHCPv6 or IPv6 Router
Advertisements. Configure those separately if needed.

## Runtime changes and dnsmasq

| Variable | Default | Purpose |
| --- | --- | --- |
| `router_network_apply_runtime_changes` | `true` | Run network reload and dnsmasq restart handlers |
| `router_network_force_dnsmasq_restart` | `false` | Request a dnsmasq restart even without a DHCP configuration change |

DHCP changes restart dnsmasq only when the UCI configuration changes.
Set `router_network_force_dnsmasq_restart: true` to force a restart,
for example to retry a previously failed restart.

For controlled configuration-only runs, set
`router_network_apply_runtime_changes: false`. The role still commits
UCI settings, but skips the network reload and dnsmasq restart handlers.
This is intended for tests or carefully planned maintenance, not normal
router configuration; runtime settings remain unapplied until the
relevant services are reloaded.

## Example: complete interface and DHCP configuration

```yaml
---
router_network_interface_mode: static
router_network_interfaces:
  lan:
    ipaddr: 192.0.2.1
    netmask: 255.255.255.0
    dhcp:
      enabled: true
  wan:
    ipaddr: 192.0.2.2
    netmask: 255.255.255.252
    gateway: 192.0.2.1
    dns:
      - 192.0.2.53
```

The example is illustrative only; choose addresses, routes, and DHCP
settings that match the actual network topology.

## Physical interface names by MAC address

Some x86 routers expose physical Ethernet ports as `eth0`, `eth1`, and
so on, but the kernel's probe order does not necessarily match the labels
printed on the chassis. Use `router_network_interfaces_names` to assign stable
Linux interface names by each physical NIC's MAC address:

```yaml
router_network_interfaces_names:
  - mac: "7c:5a:1c:6a:ff:74"
    name: eth0
  - mac: "7c:5a:1c:6a:ff:75"
    name: eth1
  - mac: "7c:5a:1c:6a:ff:76"
    name: eth2
  - mac: "7c:5a:1c:6a:ff:77"
    name: eth3
```

The role renders these entries into `/etc/config/iface_names` and installs
`/etc/init.d/iface_names`. The init service runs at boot priority 15, before
the standard network service, and identifies physical interfaces through
their MAC addresses. Virtual interfaces without a physical `device` link
are ignored. All configured interfaces are first moved to temporary names
before final names are assigned, allowing swaps without name collisions.

Mappings are optional and are not applied immediately during an Ansible
run: they take effect on the next boot. If the variable is omitted, the role
does not manage this service. Set it to an empty list to remove a previously
managed service and its configuration. The service validates the mapping
before renaming, logs missing MAC addresses and conflicts to the system
log, and refuses duplicate MAC addresses, duplicate names, invalid names,
or target names occupied by unrelated interfaces. It also refuses to start
renaming if a temporary `pn_tmp<N>` name is already occupied, or if any
mapped interface that needs renaming is administratively up (`IFF_UP`).
These checks apply to the mapping as a whole: one conflict prevents all
configured renames, including otherwise valid entries. Linux interface names
are limited to 15 characters. Both the init script and its
`/etc/rc.d/S15iface_names` boot symlink are added to `/etc/sysupgrade.conf`,
so the service remains enabled after a configuration-preserving sysupgrade.
The UCI configuration is already covered by OpenWrt's normal configuration
backup.

The Sophos SG-115r3 is one example of hardware where MAC-based mapping is
useful. Keep the MAC-to-label data in host-specific inventory variables
when different routers have different physical port layouts.

### Identify which Linux interface belongs to each physical port

Before creating the MAC mapping, identify which Linux interface corresponds
to each labelled Ethernet socket. On the router, run the following as root:

```sh
for i in /sys/class/net/eth*; do
    ip link set "$(basename "$i")" up
done

while true; do
    for i in /sys/class/net/eth*; do
        printf '%s=%s ' "$(basename "$i")" "$(cat "$i/carrier")"
    done
    echo
    sleep 1
done
```

Connect a cable to one physical port at a time and watch which interface
reports `carrier=1`. That is the interface whose physical link has been
detected. Disconnect the cable again before testing the next port. Record
the interface name and its MAC address (available in
`/sys/class/net/<interface>/address`) for the inventory mapping above.

This checks physical link carrier, not the administrative `UP` flag:
`carrier=1` means a link partner is detected. The command brings all
matching `eth*` interfaces administratively up so that carrier detection
works. Run it locally or with a recovery path available; changing link state
can affect network connectivity. Stop the loop with Ctrl-C when finished.

The interfaces remain administratively up after stopping the loop. Do not
invoke `/etc/init.d/iface_names start` in this state: the service deliberately
refuses to rename interfaces that are up. Configure the MAC mapping and reboot
the router to apply it. The boot-time service runs before netifd brings the
interfaces up, so no manual shutdown of the interfaces is needed.

## Bridges and 802.1Q VLAN devices

`router_network_devices` lists the bridges and ordinary 802.1Q VLAN devices
that the role creates, updates, or removes in `/etc/config/network`:

```yaml
router_network_devices:
  - name: br-lan
    type: bridge
    ports:
      - lan1
      - lan2
      - wan.69
  - name: wan.69
    type: 8021q
    ifname: wan
    vid: 69
  - name: br-guest
    type: bridge
    bridge_empty: true
  - name: br-old
    type: bridge
    state: absent
```

| Key | Applies to | Purpose |
| --- | --- | --- |
| `name` | all | Device name, 1 to 15 ASCII characters without whitespace, slashes, or colons; `.` and `..` are invalid |
| `type` | all | `bridge` or `8021q` |
| `state` | all | `present` (default) or `absent` |
| `ports` | `bridge` | Complete list of member ports; `[]` removes all ports |
| `bridge_empty` | `bridge` | Bring the bridge up even without any port |
| `vlan_filtering` | `bridge` | `false` turns VLAN filtering off; `true` is only validated so far, see below |
| `ifname` | `8021q` | Parent device, required unless `state: absent` |
| `vid` | `8021q` | VLAN ID from 1 through 4094, required unless `state: absent` |

Without `bridge_empty: true`, OpenWrt does not bring up a bridge until it has
a port, for example one attached by the wireless configuration.

### Which configuration the role changes

- Devices are matched by `name`. An existing `config device` section with
  that name and type is updated in place, including the shipped `br-lan`.
  Otherwise a new section is created.
- Only the listed keys are written. Omit `ports`, `bridge_empty`, or
  `vlan_filtering` to leave the existing value untouched. Other options of
  the section, such as an MTU or STP setting, always stay untouched.
- Devices that are not listed stay untouched. Deleting an entry from the
  list therefore does not remove the device; set `state: absent` instead.
- The role stops before changing anything if several sections share a listed
  name, if the existing section has a different type, or if a declared port
  already belongs to another bridge, including an interface with the legacy
  `type: bridge`. It also refuses to remove a device that an existing bridge,
  VLAN device, or interface would still use, to duplicate an existing parent and VLAN
  ID, and to make a device depend on itself through other devices. If a port,
  parent, or interface uses a name such as `lan.10` without its own device
  section, that counts as VLAN 10 on `lan`. To move a port, also list the
  other bridge with its new `ports`.
- If writing the settings fails partway, the role discards its own changes and
  stops. Other uncommitted changes in `network` stay staged. If a run is
  interrupted while writing, the next run stops and explains how to check
  the copy of these changes in `/tmp/router-network-staged/network`.

**Caution:** `ports` replaces the current port list. If you manage the router
through `br-lan`, a missing port can lock you out. `vlan_filtering: false` on
a bridge that has bridge VLANs puts all its ports into one network.

To remove a device that an interface uses, give the interface another
`device` in the same run, or delete the interface first.

### Validation rules

An 802.1Q device's name must differ from its parent, and each parent/VLAN ID
pair must be unique. When an 802.1Q parent is itself declared as an 802.1Q
device, declare that parent before its child in `router_network_devices`.
This ordering prevents cyclic VLAN parent dependencies while allowing nested
VLAN devices. Device names must be unique, as must the member ports within
each bridge. A port may belong to only one bridge, and a device with
`state: absent` cannot be used as a port or parent. Device and interface
names are case-sensitive. Unknown keys are rejected.

## Bridge VLANs (validation only)

**Important:** The role validates DSA bridge VLANs but does not configure
them yet. Bridges with `vlan_filtering: true` are therefore left unchanged as
well, because without their VLANs all ports would share one network. The role
reports each bridge it skips.

`router_network_bridge_vlans` describes DSA bridge VLAN membership using
explicit semantics rather than UCI's compact port notation:

```yaml
router_network_bridge_vlans:
  - device: br-lan
    vlan: 69
    local: true
    ports:
      - name: lan1
        mode: untagged
        pvid: true
      - name: lan2
        mode: tagged
```

Each entry must reference a VLAN-aware bridge declared in
`router_network_devices`, and every listed port must be a member of that
bridge. VLAN IDs must be unique per bridge, as must interface names within an
entry. Modes are `tagged` or `untagged`; PVID membership must be untagged.
Multiple access ports may be marked as PVID in the same VLAN, but each
bridge port may be marked as PVID in only one VLAN. The optional `local`
flag must be boolean.
