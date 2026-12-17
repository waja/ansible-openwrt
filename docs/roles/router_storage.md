# Router storage role

The router_storage role detects the OpenWrt x86/64 SquashFS root
partition and writable overlay layout. It can optionally expand the root
partition and overlay filesystem when unused space remains on a supported
SCSI/SATA or VirtIO disk.

The role is deliberately separate from site.yml. Storage expansion
changes partition and filesystem geometry and causes OpenWrt to reboot
twice. It must never happen as a side effect of the normal router
configuration.

## Inspect storage

Run the dedicated playbook without enabling expansion:

    ansible-playbook -i inventory.ini playbooks/storage.yml --limit router1 \
      -e '{"router_storage_expand_root": false, "router_storage_mounts": []}'

The command explicitly disables both root expansion and external mounts,
so it remains an inspection-only operation even when the inventory defines
mounts. To apply configured external mounts, run a separate, explicit
invocation:

    ansible-playbook -i inventory.ini playbooks/storage.yml --limit router1 \
      -e '{"router_storage_expand_root": false}'

Detection is read-only. The role reports one of these states:

| State | Meaning |
| --- | --- |
| required | Unused space remains after the root partition |
| partial | Partition expanded; overlay filesystem still needs expansion |
| not_required | The partition and overlay already use available capacity |
| unsupported | Platform, filesystem, or disk type is unsupported |
| unknown | The layout could not be identified safely |

The initial implementation supports OpenWrt 25.12.x x86/64 SquashFS
combined images with an ext4 loop-backed overlay, using /dev/sdX or
/dev/vdX disks. NVMe and other device layouts
are deliberately not modified. The official OpenWrt expansion procedure
documents an NVMe issue that can leave the system unbootable.

## Expand root storage

Expansion is disabled by default. An already expanded system is reported
as not_required and left unchanged, even when expansion is enabled.

    router_storage_expand_root: false

Enable it explicitly for a selected host or invocation:

    ansible-playbook -i inventory.ini playbooks/storage.yml \
      --limit router1 -e router_storage_expand_root=true

When enabled, the role:

1. Requires an unambiguous supported SquashFS layout with unused space.
2. Installs the expansion prerequisites using the detected OpenWrt
   package manager.
3. Installs the reviewed, repository-versioned resize scripts under
   `/etc/uci-defaults/` and persists both paths in `/etc/sysupgrade.conf`.
4. Clears stale resize markers if the virtual disk has grown again.
5. Starts the appropriate partition/filesystem expansion stage.
6. Waits for SSH to return after the required reboots.
7. Re-detects the storage layout and requires the final
   not_required state.

Expansion does not depend on a runtime download from the OpenWrt Wiki.
Both resize scripts are retained across sysupgrade through
`/etc/sysupgrade.conf`.

Do not run expansion against a production router without a verified
backup and a maintenance window. The first implementation is intended
for disposable x86/64 test VMs. The official procedure and its limitations
are documented at
[OpenWrt: Expanding root partition and filesystem][openwrt-expand-root].

## Root expansion limitations

- Detection and expansion are limited to x86/64 SquashFS combined images.
- Supported root disks are currently /dev/sdX and /dev/vdX.
- NVMe, MMC, device-mapper, encrypted, and ambiguous layouts are
  not supported.
- The reboot wait checks the target's SSH port from the Ansible control
  node. Environments where SSH is reachable only through a jump host
  may need a different wait strategy.
- Full expansion has been validated on a disposable OpenWrt 25.12.5
  x86/64 VM clone. The original Proxmox template was not modified.

## Optional external storage mounts

The same role can optionally manage external filesystems, independently of
root expansion. Mounts are disabled by default:

    router_storage_mounts: []

Configure each filesystem by its stable UUID. The target defaults to
`/opt` and the filesystem to `ext4`. Supported filesystems are `ext4`,
`btrfs`, `vfat`, and `exfat`; other filesystem types are rejected. Use a
canonical UUID for ext4 and Btrfs, or the `1234-ABCD` volume identifier for
VFAT and exFAT. The role installs `kmod-fs-ext4` and `btrfs-progs` when
needed. Hardware-specific and other filesystem kernel modules belong in the
per-mount `packages` list; they are not installed automatically for every
router.

Mount options are optional; when omitted, no additional filesystem options
are passed. When specified, the role checks the effective options reported
by `/proc/mounts` and fails if it cannot verify that a requested option is
active. For VFAT and exFAT, use four-digit permission masks such as
`umask=0022`; the verifier accounts for `umask` being reported as `fmask`
and `dmask` by the kernel. It also accounts for known representations and
defaults, including ext4 `commit=5` and ext4 `nodiscard`. This is not a
universal interpreter for all Linux mount options: options whose effective
representation differs from the requested value may be rejected unless the
verifier explicitly handles them.

For example, the MikroTik hEX S needs its MediaTek MMC driver in addition
to the filesystem support managed by the role:

    router_storage_mounts:
      - name: opt
        uuid: "00000000-0000-0000-0000-000000000000"
        target: /opt
        filesystem: ext4
        options: "noatime"
        packages:
          - kmod-mmc-mtk

The role installs `block-mount`, `rpcd`, `ubus`, `jsonfilter`, the
required filesystem packages, and the explicitly requested hardware-specific
packages before device discovery. The UCI RPC packages allow persistence to
use a short-lived, isolated UCI session rather than committing changes staged
by another process. The package manager resolves dependencies such as
`kmod-mmc` for `kmod-mmc-mtk`. It runs `/sbin/kmodloader` so newly installed
modules are available immediately; a reboot is not required for this step.
It then checks the UUID, filesystem, fstab conflicts, and target directory.
Each verified mount is persisted immediately in its named section in
`/etc/config/fstab`.
It enables the fstab init service for subsequent boots. At runtime it mounts
only the configured device directly; it does not run the global
`block mount` or `block umount` commands, which could affect unrelated
mounts.

Removing an entry from `router_storage_mounts` does not delete its previously
managed `router_storage_<name>` section from `/etc/config/fstab`. That
section remains enabled and may continue mounting the filesystem at boot.
When retiring a managed mount, remove its obsolete section manually on
the router and commit the configuration:

    uci -q delete fstab.router_storage_<name>
    uci commit fstab

Replace `<name>` with the entry's configured name. The role deliberately
does not automatically delete sections for entries that are no longer
declared, so unrelated or temporarily omitted configuration is preserved.

Existing fstab sections are preserved. Conflict checks cover enabled
fstab entries; runtime-only ancestor mounts that are not represented in
fstab must be checked separately before applying a new mount. A conflicting
UUID or target,
a non-mount section using the managed name, an already-mounted device at
another target, a conflicting mount at or overlapping the target, or a
non-empty target directory when a new mount must be created causes a clear
failure. An
already-mounted matching filesystem at the target may contain data. A target
directory is created if absent.
System directories and target paths with symbolic links or untrusted
writable ancestors are rejected. No partitioning, formatting, filesystem
repair, or device auto-selection is performed.

The default mount behavior is intentionally not `noexec`: `/opt` is used
for installed programs, including the Tailscale manager use case in issue
[#173](https://github.com/waja/ansible-openwrt/issues/173). A `noexec`
mount would prevent those programs from running. UUIDs identify a filesystem
but do not authenticate its contents. For removable media that is not fully
trusted, explicitly consider `options: "noexec,nosuid,nodev"`; these options
reduce risk but do not prevent all execution of untrusted content:
`noexec` blocks direct execution, but an interpreter may still run a script
from the filesystem. `nosuid` and `nodev` prevent set-user-ID bits and device
nodes from being used from that filesystem.

For the MikroTik hEX S, the example kernel modules are hardware-specific
and must be verified against the exact device and OpenWrt image. Filesystem
creation and partitioning are intentionally manual prerequisites.

On the target router, validate the setup before relying on persistent
services:

1. Confirm that `block info` reports the configured UUID and expected
   filesystem type for exactly one device.
2. Apply the role and confirm that the requested target is mounted from
   that device.
3. Apply the role a second time and confirm that it makes no mount changes
   and does not create duplicate fstab sections.
4. Compare `/etc/config/fstab` before and after to confirm unrelated
   sections remain unchanged.
5. Reboot the router and confirm that the filesystem is mounted at the
   configured target again.

Physical validation on a MikroTik hEX S remains outstanding; these
checks are the required acceptance procedure, not a claim that the
hardware test has already passed.

Each mount is persisted immediately after successful verification. If a later
entry fails, earlier successful mounts therefore retain their boot
configuration. If fstab persistence fails, the role leaves the current
`/etc/config/fstab` in place and retains a backup instead of replacing the
whole file; this avoids overwriting changes committed concurrently by another
writer.
Inspect the managed section and compare it with the reported backup before
retrying. If post-mount verification fails, the role attempts to
unmount a mount created by the current invocation. If the unmount fails,
for example because the target is busy, a warning is logged and the mount
stays active. Check for that warning and unmount the target after resolving
the cause. Do not run this role concurrently against the same router. Stop
services that write to a target during its initial mount: a separate process
could otherwise populate the target between the emptiness check and the
mount operation.

[openwrt-expand-root]: https://openwrt.org/docs/guide-user/advanced/expand_root
