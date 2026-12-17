#!/bin/sh
set -eu
HELPER=${1:?usage: test-router-storage-btrfs-default.sh HELPER}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
BIN="$TMP/bin"
mkdir -p "$BIN"
cat > "$BIN/btrfs" <<'EOF'
#!/bin/sh
case "$1:$2" in
  inspect-internal:rootid)
    printf '%s\n' "$MOUNTED_SUBVOLUME_ID"
    ;;
  subvolume:get-default)
    printf 'ID %s gen 10 top level 5 path @\n' "$DEFAULT_SUBVOLUME_ID"
    ;;
  *)
    exit 2
    ;;
esac
EOF
chmod +x "$BIN/btrfs"
cat > "$BIN/stat" <<'EOF'
#!/bin/sh
[ "$1" = "-c" ] && [ "$2" = "%i" ] || exit 2
printf '%s\n' "$TARGET_INODE"
EOF
chmod +x "$BIN/stat"
PATH="$BIN:$PATH"
export PATH
MOUNTED_SUBVOLUME_ID=256
DEFAULT_SUBVOLUME_ID=256
TARGET_INODE=256
export MOUNTED_SUBVOLUME_ID DEFAULT_SUBVOLUME_ID TARGET_INODE
# shellcheck disable=SC1090
. "$HELPER"
verify_btrfs_default_subvolume /mnt/data ||
  { echo "FAIL: default @ subvolume was rejected" >&2; exit 1; }
TARGET_INODE=257
export TARGET_INODE
if verify_btrfs_default_subvolume /mnt/data 2>/dev/null; then
  echo "FAIL: ordinary directory inside default subvolume was accepted" >&2
  exit 1
fi
TARGET_INODE=256
export TARGET_INODE
DEFAULT_SUBVOLUME_ID=5
export DEFAULT_SUBVOLUME_ID
if verify_btrfs_default_subvolume /mnt/data 2>/dev/null; then
  echo "FAIL: non-default @ subvolume was accepted" >&2
  exit 1
fi
echo "Btrfs default-subvolume tests passed."
