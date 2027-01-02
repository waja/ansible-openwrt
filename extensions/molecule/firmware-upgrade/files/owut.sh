#!/bin/sh
# Test double for OWUT. It never flashes anything. /root/owut.mode selects
# the behavior and /root/owut.calls records the requested sub-commands.

command=$1
shift
while [ $# -gt 1 ]; do
  case "$1" in
    --version-to) version=$2 ;;
    --image) image=$2 ;;
  esac
  shift 2
done

mode=$(cat /root/owut.mode)
dir=/tmp/router-firmware-upgrade
code=r99999-0123456789
echo "$command" >> /root/owut.calls

case "$command" in
  check)
    installed=$(ubus call system board | jsonfilter -e '@.release.version')
    echo "Version-from   $installed r1-0123456789 (kernel 6.12.1)"
    echo "Version-to     $version $code (kernel 6.12.2)"
    if [ "$mode" = check_error ]; then
      echo 'ERROR: Checks reveal errors, do not upgrade' >&2
      exit 1
    elif [ "$mode" = package_downgrade ]; then
      echo 'WARNING: Checks reveal package downgrades,' \
        "upgrade still possible with '--force'" >&2
    elif [ "$installed" = "$version" ]; then
      echo 'There are no changes, upgrade not necessary'
    else
      echo 'It is safe to proceed with an upgrade'
    fi
    ;;
  download)
    if [ "$mode" = stalled ]; then
      sleep 300 >/dev/null 2>&1
      exit 1
    fi
    [ "$mode" != download_error ] || exit 1
    # Accept the build on the second attempt.
    if [ "$mode" = overload ] &&
      [ "$(grep -c '^download$' /root/owut.calls)" = 1 ]; then
      echo 'Status:   server overload, queue contains too many build' \
        'requests: 201'
      echo 'ERROR: Build failed with status 529 (--version-to' \
        "$version --device x86/64:generic:ext4)" >&2
      exit 1
    fi
    [ "$mode" != wrong_image ] || version=25.12.9
    echo "$version" > "$image"
    # Like the build server, name packages without their ABI version.
    ubus call rpc-sys packagelist '{"all": true}' | awk -F '"' \
      -v version="$version" -v code="$code" -v mode="$mode" '
      BEGIN {
        printf "{\"version_number\": \"%s\", ", version
        printf "\"version_code\": \"%s\", \"manifest\": {", code
        if (mode == "missing_package") printf "\"new-dependency\": \"1-r1\", "
      }
      NF == 5 {
        if (mode == "wrong_package" && $2 == "busybox") $4 = "0-r0"
        if (mode == "wrong_library" && $2 == "libubox") $4 = "0-r0"
        if (mode == "dropped_packages" && $2 ~ /^(owut|libubox)$/) next
        printf "%s\"%s\": \"%s\"", separator, $2, $4
        separator = ", "
      }
      END { print "}}" }' > "$dir/firmware-manifest.json"
    ;;
  install)
    if [ "$mode" = install_stalled ]; then
      sleep 300 >/dev/null 2>&1
      exit 1
    fi
    if [ "$mode" = install_error ]; then
      echo 'ERROR: sysupgrade validation failed' >&2
      exit 1
    fi
    if [ "$mode" != old_firmware ]; then
      sed -i -e "s/^VERSION=.*/VERSION=\"$(cat "$image")\"/" \
        -e "s/^BUILD_ID=.*/BUILD_ID=\"$code\"/" /usr/lib/os-release
    fi
    # A reboot empties /tmp.
    rm -rf "$dir"
    ;;
  *)
    exit 1
    ;;
esac
