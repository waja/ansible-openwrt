#!/bin/sh
set -eu
HELPER=${1:?usage: test-router-storage-target-overlap.sh HELPER}
# shellcheck disable=SC1090
. "$HELPER"
assert_overlap() {
  if ! targets_overlap "$1" "$2"; then
    echo "FAIL: expected overlap: $1 / $2" >&2
    exit 1
  fi
}
assert_disjoint() {
  if targets_overlap "$1" "$2"; then
    echo "FAIL: unexpected overlap: $1 / $2" >&2
    exit 1
  fi
}
assert_overlap /mnt/data /mnt/data
assert_overlap /mnt/data /mnt/data/cache
assert_overlap /mnt/data/cache /mnt/data
assert_overlap / /mnt/data
assert_overlap /mnt/data /
assert_disjoint /mnt/data /mnt/database
assert_disjoint /mnt/data /mnt/other
echo "Mount target overlap tests passed."
