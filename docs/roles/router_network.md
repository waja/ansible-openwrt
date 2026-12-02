# Network role

The `router_network` role configures IPv4 addressing on explicitly
listed OpenWrt network interface sections. It can also enable or disable
the IPv4 DHCP server for each listed interface. Unlisted interfaces are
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
| `router_network_interface_mode` | `dhcp` | Addressing mode for every listed interface: `dhcp` or `static` |
| `router_network_interfaces` | `{}` | Mapping of existing interface section names to settings |
| `router_network_interfaces_names` | not set | Optional list of physical interface MAC-to-name mappings |

The default empty mapping makes no interface changes. Only list interfaces
that this role should manage. One addressing mode applies to every
interface in the mapping; mixed DHCP/static interface modes are not
supported. IPv6 configuration is outside this role's scope.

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

Each listed interface needs an IPv4 address and netmask. Gateway and DNS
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

Interface changes are committed through one UCI transaction and notify
the network reload handler.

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
omitted from `router_network_interfaces` are also left untouched.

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

## Declarative topology schema (validation foundation)

Two optional lists define the intended input model for wired network
topology. This initial implementation validates their structure before
applying existing interface configuration; it does not yet create or
modify network devices or DSA bridge VLAN entries.

`router_network_devices` accepts bridge and ordinary 802.1Q VLAN devices:

```yaml
router_network_devices:
  - name: br-lan
    type: bridge
    vlan_filtering: true
    ports:
      - lan1
      - lan2
  - name: wan.69
    type: 8021q
    ifname: wan
    vid: 69
```

Bridge ports are optional, allowing empty bridges. The optional
`vlan_filtering` flag must be boolean; it must be `true` when bridge VLAN
entries are defined for that bridge. Both topology variables and all
nested bridge/VLAN `ports` values must be lists. An 802.1Q device requires
a parent `ifname` and an integer VLAN ID from 1 through 4094. Its name must
differ from its parent, and each parent/VLAN ID pair must be unique. When
an 802.1Q parent is itself declared as an 802.1Q device, declare that
parent before its child in `router_network_devices`. This ordering
prevents cyclic VLAN parent dependencies while allowing nested VLAN
devices. Device names must be unique, as must the member ports within
each bridge. A physical port may belong to only one bridge. Device and
interface names are case-sensitive.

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

**Important:** These topology variables are validation-only in this
implementation step. They do not yet configure the router's topology.
