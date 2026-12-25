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

    ansible-playbook -i inventory.ini playbooks/storage.yml --limit router1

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

    ansible-playbook -i inventory.ini playbooks/storage.yml \\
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
[OpenWrt: Expanding root partition and filesystem](https://openwrt.org/docs/guide-user/advanced/expand_root).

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

## Mount external storage

The role can mount existing ext4 filesystems, for example an SD card at
`/opt`. It is disabled by default and independent of root expansion. The
role never partitions or formats a device.

    router_storage_mounts:
      - name: opt
        uuid: 00000000-0000-0000-0000-000000000000
        target: /opt
        packages:
          - kmod-mmc-mtk

`target` defaults to `/opt`. `packages` lists hardware drivers, such as
`kmod-mmc-mtk` for the MikroTik hEX S. Read the UUID with `block info`
on the router, after the driver is installed.

    ansible-playbook -i inventory.ini playbooks/storage.yml --limit router1

The role writes one `router_storage_<name>` section to
`/etc/config/fstab`, enables the fstab service, and runs `block mount` if
the target is not mounted yet. It stops before changing
fstab if the UUID does not match exactly one ext4 device, the filesystem
is already mounted at another target, the target is a bind mount of only a
subdirectory of that filesystem, the target contains a symlink, holds data
or cannot be listed, or another enabled entry uses the same UUID or target.
Targets must not be nested inside each other or inside the target of
another enabled entry. If mounting itself fails, the section stays in place
and the role reports an error with the commands to remove it.

With several mounts, all entries are checked before any of them is written.
If one of them fails to mount afterwards, the others stay mounted.

Do not run the role twice at the same time against the same router. The
runs do not lock each other out, so the last one to write an entry wins,
and after a reboot another filesystem may be mounted than the one verified.

To change `target` later, unmount the filesystem on the router first, for
example with `umount /opt`, and then run the role again.

Removing an entry from the inventory does not remove the mount. Delete it
on the router:

    uci delete fstab.router_storage_<name>
    uci commit fstab

### Side effects of `block mount`

`block mount` cannot be limited to one entry. It does what OpenWrt also
does at boot, so it can affect other storage:

- mounts every other enabled fstab entry that is present and not mounted
- enables configured swap partitions and swap files
- runs a filesystem check first where `check_fs` is set
- creates missing mount directories and replaces a symlink at a mount point
- mounts unlisted filesystems below `/mnt` if `anon_mount` is set, and
  enables unlisted swap partitions if `anon_swap` is set

It does not unmount anything. Before the first run, check `uci show fstab`
and disable entries that must not be activated now.

Not supported: other filesystems and mount options.

Molecule cannot mount filesystems. Mounting, an unchanged second run, and
the mount after a reboot were validated on a MikroTik hEX S with OpenWrt
25.12.6 and an ext4 SD card. The packages were already installed.

## Full upstream expansion script

The complete OpenWrt Wiki `expand-root.sh` script is vendored at
[`roles/router_storage/files/expand-root.sh`](../../roles/router_storage/files/expand-root.sh).
It is kept as a standalone reference and is **not currently installed or
executed by the `router_storage` role**. The role's existing, narrowly
supported resize path remains unchanged.

The vendored script retains the upstream functionality, including the
partition-resize stage, MBR disk-ID preservation and fallback handling,
ext4 and f2fs overlay growth, native ext4 root-filesystem handling,
sysupgrade persistence, and the optional interactive `--update` mode.
The `--update` mode still downloads the current Wiki code block manually;
normal use of the repository snapshot does not require that download.

Source: [OpenWrt Wiki – Expanding root partition and filesystem](https://openwrt.org/docs/guide-user/advanced/expand_root), code block 3.
The OpenWrt Wiki states that, except where otherwise noted, its content is
licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
This file is a verbatim vendored snapshot; changes made downstream should be
identified as modifications to the upstream version.
