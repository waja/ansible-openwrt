#!/bin/sh
set -eu

SCRIPT_PATH="${1:?path to iface_names script required}"
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/iface-names-test.XXXXXX") || {
        printf 'FAIL: could not create private test directory.\\n' >&2
        exit 1
}
SYS_CLASS_NET="$TEST_ROOT/sys/class/net"
BIN_DIR="$TEST_ROOT/bin"
RENAME_LOG="$TEST_ROOT/rename.log"
export RENAME_LOG

cleanup() { rm -rf "$TEST_ROOT"; }
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

mkdir -p "$SYS_CLASS_NET" "$BIN_DIR"
export SYS_CLASS_NET PATH="$BIN_DIR:$PATH"

cat > "$BIN_DIR/ip" <<'IP'
#!/bin/sh
set -eu
[ "$1" = link ] && [ "$2" = set ] && [ "$3" = dev ] || exit 2
name="$4"
case "$5" in
        down|up) : ;;
        name)
                printf '%s -> %s\n' "$name" "$6" >> "$RENAME_LOG"
                flags=$(cat "$SYS_CLASS_NET/$name/flags" 2>/dev/null) || exit 1
                [ $((flags & 1)) -eq 0 ] || exit 1
                if [ "${FAIL_RENAME_TO:-}" = "$6" ]; then
                        exit 1
                fi
                mv "$SYS_CLASS_NET/$name" "$SYS_CLASS_NET/$6"
                ;;
        *) exit 2 ;;
esac
IP
chmod +x "$BIN_DIR/ip"

logger() { :; }
config_load() { return 0; }
config_foreach() {
        callback="$1"; wanted_type="$2"
        for section in $SECTIONS; do
                eval "section_type=\${${section}_type-}"
                [ "$section_type" = "$wanted_type" ] || continue
                "$callback" "$section"
        done
}
config_get() {
        variable="$1"; section="$2"; option="$3"
        eval "value=\${${section}_${option}-}"
        eval "$variable=\$value"
}

. "$SCRIPT_PATH"

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
add_iface() {
        name="$1"; mac="$2"; physical="${3:-yes}"
        mkdir -p "$SYS_CLASS_NET/$name"
        [ "$physical" = no ] || : > "$SYS_CLASS_NET/$name/device"
        printf '%s\n' "$mac" > "$SYS_CLASS_NET/$name/address"
        printf '%s\n' "0x1000" > "$SYS_CLASS_NET/$name/flags"
}
reset_fixture() {
        rm -rf "$SYS_CLASS_NET"
        mkdir -p "$SYS_CLASS_NET"
        : > "$RENAME_LOG"
        SECTIONS=''
}
set_mapping() {
        section="$1"; mac="$2"; name="$3"
        SECTIONS="$SECTIONS $section"
        eval "${section}_type=\${4:-port}"
        eval "${section}_mac=\$mac"
        eval "${section}_name=\$name"
}
assert_mac() {
        [ "$(cat "$SYS_CLASS_NET/$1/address")" = "$2" ] || fail "wrong MAC on $1"
}

# Swaps work and a second run is idempotent.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface eth1 02:00:00:00:00:02
set_mapping port0 02:00:00:00:00:01 eth1
set_mapping port1 02:00:00:00:00:02 eth0
set_mapping ignored0 invalid invalid0 other
start || fail "interface swap failed"
assert_mac eth1 02:00:00:00:00:01
assert_mac eth0 02:00:00:00:00:02
start || fail "second run was not idempotent"

# An unrelated interface occupying a target name is rejected before mutation.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface lan0 02:00:00:00:00:99 no
set_mapping port0 02:00:00:00:00:01 lan0
if start; then fail "occupied target name was accepted"; fi
assert_mac eth0 02:00:00:00:00:01

# A pre-existing temporary name is rejected before mutation.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface pn_tmp0 02:00:00:00:00:99 no
set_mapping port0 02:00:00:00:00:01 lan0
if start; then fail "occupied temporary name was accepted"; fi
assert_mac eth0 02:00:00:00:00:01

# Missing hardware is harmless; available mappings are still applied.
reset_fixture
add_iface eth0 02:00:00:00:00:01
set_mapping port0 02:00:00:00:00:99 lan0
set_mapping port1 02:00:00:00:00:01 wan0
start || fail "missing hardware prevented available mappings from being applied"
assert_mac wan0 02:00:00:00:00:01

# A MAC shared by multiple physical interfaces is rejected before mutation.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface eth1 02:00:00:00:00:01
set_mapping port0 02:00:00:00:00:01 lan0
if start; then fail "ambiguous physical MAC address was accepted"; fi
[ -d "$SYS_CLASS_NET/eth0" ] || fail "eth0 was renamed despite an ambiguous MAC"
[ -d "$SYS_CLASS_NET/eth1" ] || fail "eth1 was renamed despite an ambiguous MAC"
[ ! -e "$SYS_CLASS_NET/lan0" ] || fail "target name was created for an ambiguous MAC"
[ ! -e "$SYS_CLASS_NET/pn_tmp0" ] || fail "temporary name was created for an ambiguous MAC"

# Invalid MAC addresses and duplicate target names are rejected.
reset_fixture
add_iface eth0 02:00:00:00:00:01
set_mapping port0 invalid lan0
if start; then fail "invalid MAC address was accepted"; fi

reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface eth1 02:00:00:00:00:02
set_mapping port0 02:00:00:00:00:01 lan0
set_mapping port1 02:00:00:00:00:02 lan0
if start; then fail "duplicate target names were accepted"; fi


# A failed temporary rename restores every interface already moved.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface eth1 02:00:00:00:00:02
set_mapping port0 02:00:00:00:00:01 lan0
set_mapping port1 02:00:00:00:00:02 wan0
FAIL_RENAME_TO=pn_tmp1
export FAIL_RENAME_TO
if start; then fail "failed temporary rename was accepted"; fi
unset FAIL_RENAME_TO
assert_mac eth0 02:00:00:00:00:01
assert_mac eth1 02:00:00:00:00:02


# A failed final rename rolls back interfaces already assigned their target names.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface eth1 02:00:00:00:00:02
set_mapping port0 02:00:00:00:00:01 lan0
set_mapping port1 02:00:00:00:00:02 wan0
FAIL_RENAME_TO=wan0
export FAIL_RENAME_TO
if start; then fail "failed final rename was accepted"; fi
unset FAIL_RENAME_TO
assert_mac eth0 02:00:00:00:00:01
assert_mac eth1 02:00:00:00:00:02


# An interface which is already up is rejected before any rename.
reset_fixture
add_iface eth0 02:00:00:00:00:01
add_iface eth1 02:00:00:00:00:02
set_mapping port0 02:00:00:00:00:01 lan0
set_mapping port1 02:00:00:00:00:02 wan0
printf '%s\n' "0x1001" > "$SYS_CLASS_NET/eth1/flags"
if start; then fail "up interface was accepted for renaming"; fi
[ ! -s "$RENAME_LOG" ] || fail "rename was attempted while an interface was up"
assert_mac eth0 02:00:00:00:00:01
assert_mac eth1 02:00:00:00:00:02

printf 'All MAC-based interface naming tests passed.\n'
