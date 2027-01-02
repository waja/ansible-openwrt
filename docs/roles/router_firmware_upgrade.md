# Firmware upgrade role

The `router_firmware_upgrade` role installs an explicitly requested
OpenWrt release. It uses OWUT to have an image built that contains the
installed packages in the versions available for that release, and
`sysupgrade` to install it. It never runs `apk upgrade`.

The role supports stable OpenWrt releases from 25.12 onwards. It is not part
of `playbooks/site.yml`.

> [!WARNING]
> An upgrade interrupts the network, and a failed one can leave the router
> unreachable. Plan a maintenance window, know how to recover the device,
> and have physical access to it.

## Prerequisites

- The router can reach its Attended Sysupgrade server, the OpenWrt
  download server, and its package feeds.
- The control node does not depend on the router it upgrades for anything
  except the connection to that router.

## Upgrade a router

Check first. This changes nothing on the router:

```bash
ansible-playbook -i inventory.ini playbooks/firmware_upgrade.yml \
  --limit router1 --check \
  -e router_firmware_upgrade_enabled=true \
  -e router_firmware_upgrade_version=25.12.7 \
  -e router_firmware_upgrade_backup_dir="$HOME/openwrt-backups"
```

Review the OWUT output, especially warnings about missing default packages.
Check mode runs the read-only preflight, including `owut check`; it does
not create a backup, build or download an image, or start an installation.
Then run the same command without `--check`.

The role installs the `owut` package if `/usr/bin/owut` is missing. Check
mode does not install it, and without OWUT it cannot check the requested
release. To review the check result before the upgrade, install `owut`
beforehand, for example through `router_packages_list`.

Pass `router_firmware_upgrade_enabled` on the command line only. In the
inventory it would turn every later run of the playbook into an upgrade.

| Variable | Default | Purpose |
| --- | --- | --- |
| `router_firmware_upgrade_enabled` | `false` | Allow the upgrade |
| `router_firmware_upgrade_version` | empty | Exact stable release, such as `25.12.7` |
| `router_firmware_upgrade_backup_dir` | empty | Absolute directory for backups on the control node |
| `router_firmware_upgrade_owut_binary` | `router_owut_binary` or `/usr/bin/owut` | Path to the OWUT executable; the role installs OWUT only for the default path |
| `router_firmware_upgrade_removed_packages` | `[]` | Installed packages that the new image may lack |
| `router_firmware_upgrade_build_retries` | `15` | Further attempts while the build server is overloaded |
| `router_firmware_upgrade_build_retry_delay` | `120` | Seconds between these attempts |
| `router_firmware_upgrade_build_timeout` | `7200` | Seconds that one build may take, including its time in the queue |
| `router_firmware_upgrade_reconnect_timeout` | `900` | Seconds to wait for the router each time it reboots |

The playbook upgrades one router at a time. If one fails, the remaining
routers are not touched.

To update only the packages, request the release that is already installed.
OWUT then builds a new image of the same release. If nothing has changed,
the role reports that no upgrade is required.

## What the role does

1. It rejects branch names, snapshots, release candidates, older releases,
   and installed systems other than OpenWrt 25.12 or newer.
2. It installs the `owut` package if OWUT is missing at its default path.
3. It runs `owut check` for the requested release and stops on errors,
   package downgrades, or unknown results. It never uses `--force`, and it
   rejects the options `force` and `device` in the `owut` section of
   `/etc/config/attendedsysupgrade`. Other options there still apply.
4. It creates a configuration backup, copies it to the control node, and
   compares the checksums. If the router has a mounted `/boot` partition,
   the backup must fit there, because `sysupgrade` does not check this.
5. It has OWUT build and download the image. If the build server rejects
   the request because it is overloaded, the role tries again up to 15
   times, two minutes apart. These pauses add up to 30 minutes. Each
   attempt may additionally take up to two hours (7200 seconds), which
   includes the time an accepted request waits in the queue, so the
   playbook can run much longer than 30 minutes. Other build errors are
   final. OWUT verifies the checksum and lets `sysupgrade` test
   whether the image fits the device. The image manifest must name the
   requested release and contain all explicitly installed packages, except
   those listed in
   `router_firmware_upgrade_removed_packages`. Dependencies may change.
6. It installs the image and waits for the router, also if it reboots more
   than once.
7. It verifies the release, the revision, and that every package in the
   image manifest is installed in exactly the listed version. It also
   compares the hostname before and after the upgrade as a basic signal
   that the configuration backup was restored.

The hostname comparison is not a complete configuration audit. A matching
hostname does not prove that network, firewall, wireless, users, keys, or
other settings were restored correctly. Review critical settings and test
connectivity and services after the upgrade. Keep the saved backup until
the router has been checked.

Nothing is flashed if one of the steps 1 to 5 fails.

## What is kept

`sysupgrade` keeps the configuration files that packages declare and the
paths listed in `/etc/sysupgrade.conf`. Show them with
`sysupgrade --list-backup`. All other changes to the root filesystem are
lost, for example manually copied programs.

Installed packages become part of the new image. Packages that are not
available from the feeds known to the build server make the OWUT check fail.

On x86 routers with an expanded root partition, `sysupgrade` writes the
partition layout of the image again. The scripts installed by
[`router_storage`](router_storage.md) expand it afterwards, with additional
reboots. Data outside the kept paths is lost. This combination has not been
tested with this role.

## If something goes wrong

- **The playbook was interrupted during the build:** OWUT may still run on
  the router, and the role refuses to start a second one. Nothing has been
  flashed yet. Stop the reported processes with `kill`, or wait until
  they have finished.
- **The router did not reboot:** it still runs the old firmware. The error
  message contains the OWUT output, which is also available in
  `/tmp/router-firmware-upgrade/install.log` on the router.
- **The installation result is unknown:** the router is still reachable
  and has not rebooted, but OWUT has not finished. It may still be
  flashing. Do not cut the power and do not start another upgrade. Follow
  `/tmp/router-firmware-upgrade/install.log` on the router.
- **The router does not return:** do not cut its power while it may still
  be writing. Afterwards, use the failsafe mode or the recovery method of
  the device. See the
  [OpenWrt failsafe guide](https://openwrt.org/docs/guide-user/troubleshooting/failsafe_and_factory_reset).
- **The verification fails:** the router is reachable, but differs from the
  image. The error message lists the differences.

To restore a backup, copy it to `/tmp` on the router, run
`sysupgrade --restore-backup /tmp/<file>`, and reboot. Backups contain
password hashes and private keys. The role stores them with mode `0600`
and never deletes them.

## Relationship with other roles

- `router_system` owns the UCI settings of the Attended Sysupgrade client.
- `router_owut` reports available updates and never installs them.
