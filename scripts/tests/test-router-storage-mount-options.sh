#!/bin/sh
set -eu
HELPER=${1:?usage: test-router-storage-mount-options.sh HELPER}
# shellcheck disable=SC1090
. "$HELPER"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

verify_mount_options ext4 commit=5 rw,relatime,errors=remount-ro /opt ||
  fail "ext4 default commit=5 should be accepted"
verify_mount_options ext4 nodiscard rw,relatime /opt '' ||
  fail "implicit ext4 nodiscard should be accepted when ext4 reports no discard"
if verify_mount_options ext4 nodiscard rw,relatime /opt discard \
  2>/dev/null; then
  fail "nodiscard was accepted while ext4 filesystem defaults enable discard"
fi
if verify_mount_options ext4 nodiscard rw,relatime,discard /opt \
  2>/dev/null; then
  fail "nodiscard was accepted while discard is active"
fi
verify_mount_options ext4 commit=5,rw rw,relatime /opt ||
  fail "ext4 default commit=5 in an option list should be accepted"
verify_mount_options ext4 commit=5 rw,commit=5,relatime /opt ||
  fail "explicit commit=5 should be accepted"
if verify_mount_options ext4 commit=5 rw,commit=600,relatime /opt \
  2>/dev/null; then
  fail "default commit=5 was accepted despite explicit commit=600"
fi
if verify_mount_options ext4 auto rw,relatime /opt 2>/dev/null; then
  fail "unsupported auto option was accepted"
fi
if verify_mount_options ext4 nouser rw,relatime /opt 2>/dev/null; then
  fail "unsupported nouser option was accepted"
fi
if verify_mount_options ext4 defaults rw,relatime /opt 2>/dev/null; then
  fail "explicit defaults option was accepted"
fi
if verify_mount_options ext4 commit=10 rw,relatime /opt 2>/dev/null; then
  fail "non-default commit=10 was accepted without an effective value"
fi
verify_mount_options ext4 commit=10 rw,commit=10,relatime /opt ||
  fail "matching commit=10 should be accepted"
if verify_mount_options vfat commit=5 rw,relatime /opt 2>/dev/null; then
  fail "ext4-specific commit default was accepted for vfat"
fi
if verify_mount_options ext4 rw ro,relatime /opt 2>/dev/null; then
  fail "rw was accepted while effective options contain ro"
fi
if verify_mount_options ext4 ro rw,relatime /opt 2>/dev/null; then
  fail "ro was accepted while effective options lack ro"
fi
verify_mount_options ext4 noatime rw,relatime,noatime /opt ||
  fail "effective noatime should be accepted"
if verify_mount_options ext4 diratime rw,relatime,nodiratime /opt \
  2>/dev/null; then
  fail "diratime was accepted while nodiratime is active"
fi
if verify_mount_options ext4 diratime rw,relatime,noatime /opt 2>/dev/null; then
  fail "diratime was accepted while noatime is active"
fi
verify_mount_options ext4 diratime rw,relatime /opt ||
  fail "diratime should be accepted when no disabling flag is active"
verify_mount_options ext4 strictatime rw,strictatime /opt ||
  fail "explicit strictatime should be accepted"
verify_mount_options ext4 strictatime rw /opt ||
  fail "implicit strictatime should be accepted"
if verify_mount_options ext4 strictatime rw,relatime /opt 2>/dev/null; then
  fail "strictatime was accepted while relatime is active"
fi
if verify_mount_options ext4 strictatime rw,noatime /opt 2>/dev/null; then
  fail "strictatime was accepted while noatime is active"
fi
verify_mount_options vfat umask=0022 rw,fmask=0022,dmask=0022 /opt ||
  fail "vfat umask should match effective fmask and dmask"
verify_mount_options exfat umask=0022 rw,fmask=0022,dmask=0022 /opt ||
  fail "exfat umask should match effective fmask and dmask"
if verify_mount_options exfat umask=0022 rw,fmask=0077,dmask=0022 /opt \
  2>/dev/null; then
  fail "exfat umask was accepted with a mismatched fmask"
fi
if verify_mount_options vfat umask=0022 rw,fmask=0077,dmask=0022 /opt \
  2>/dev/null; then
  fail "vfat umask was accepted with a mismatched fmask"
fi
if verify_mount_options ext4 unknown=value rw,relatime /opt 2>/dev/null; then
  fail "unknown key=value option was accepted without an effective value"
fi
verify_mount_options ext4 rw rw,relatime /opt ||
  fail "effective rw should be accepted"
verify_mount_options ext4 async rw,relatime /opt ||
  fail "the implicit async default should be accepted"
verify_mount_options ext4 atime rw,relatime /opt ||
  fail "atime should be accepted when noatime is inactive"
verify_mount_options ext4 dev rw,relatime /opt ||
  fail "dev should be accepted when nodev is inactive"
verify_mount_options ext4 exec rw,relatime /opt ||
  fail "exec should be accepted when noexec is inactive"
verify_mount_options ext4 suid rw,relatime /opt ||
  fail "suid should be accepted when nosuid is inactive"

echo "All router storage mount option tests passed."
