"""Tests for the secret handoff. All secret values are generated dummies.

The router tests need Docker, the OpenSSH client, ansible-vault and the
OPENWRT_IMAGE variable. They are skipped if that variable is not set.
"""

import copy
import importlib.util
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

SCRIPTS = Path(__file__).resolve().parents[1]
HELPER = SCRIPTS / "owrt-secret-handoff.py"
SCHEMA = (
    SCRIPTS.parent
    / "docs/state-discovery/schema/discovery-bundle.schema.json"
)
sys.path.insert(0, str(SCRIPTS))

import owrt_secret_common as common

specification = importlib.util.spec_from_file_location("handoff", HELPER)
handoff = importlib.util.module_from_spec(specification)
specification.loader.exec_module(handoff)

MARKER = "DUMMY" + secrets.token_hex(8)
SPECIAL = f'{MARKER} "$(id)` ${{x}} {{{{ 7*7 }}}} \\ \u00e4\nsecond line '
WIFI = "wifi-psk:wireless.default_radio0.key"
PEER = (
    "wireguard-preshared-key:"
    'network.@wireguard_wg0[public_key="EXAMPLE="].preshared_key'
)

# Both doubles record their arguments and environment for the leak check.
RECORD = """\
import json, os, pathlib, sys, time
base = pathlib.Path(os.environ["TEST_BASE"])
with open(base / "calls.jsonl", "a") as log:
    log.write(json.dumps([sys.argv, dict(os.environ)]) + "\\n")
"""
FAKE_SSH = RECORD + """\
program = sys.stdin.read()
for name in filter(None, [os.environ.get("TEST_CREATE")]):
    pathlib.Path(name).write_text("other")
if "TEST_SLEEP_SSH" in os.environ:
    (base / "sleeping").touch()
    time.sleep(30)
sys.stdout.buffer.write((base / "response").read_bytes())
sys.stderr.write("remote detail \\x1b[31m")
sys.stdout.flush()
sys.exit(int(os.environ.get("TEST_SSH_STATUS", "0")))
"""
FAKE_VAULT = RECORD + """\
data = sys.stdin.buffer.read()
document = b'"items"' in data
mode = os.environ.get("TEST_VAULT", "")
header = b"$ANSIBLE_VAULT;1.2;AES256;migration\\n"
if sys.argv[1] == "decrypt":
    plain = bytes.fromhex(data[len(header):].decode())
    sys.stdout.buffer.write(plain[1:] if mode == "corrupt" else plain)
    sys.exit(0)
if mode == "password" or (mode == "encrypt" and document):
    sys.exit(1)
if mode == "sleep" and document:
    (base / "sleeping").touch()
    time.sleep(30)
if mode == "header":
    header = b"debug output\\n" + header
sys.stdout.buffer.write(header + data.hex().encode())
"""


def response(*values, kind="wifi-iface"):
    """Build a valid response of the router."""
    return {"items": [{"type": kind, "value": value} for value in values]}


class HandoffCase(unittest.TestCase):
    """Run the helper in a private directory with test doubles."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.private = self.base / "private"
        self.private.mkdir(mode=0o700)
        self.output = self.private / "router1.vault"
        self.password = self.base / "password"
        self.password.write_text("dummy vault password\n")
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.base / "home").mkdir()
        (self.base / "tmp").mkdir()
        self.environment = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.base / "home"),
            "TMPDIR": str(self.base / "tmp"),
            "TEST_BASE": str(self.base),
            "ANSIBLE_DEBUG": "1",
        }
        self.add_command("ssh", FAKE_SSH)
        self.add_command("ansible-vault", FAKE_VAULT)
        self.respond(response(MARKER))

    def add_command(self, name, source):
        """Put a Python program into the search path."""
        command = self.bin / name
        command.write_text(f"#!{sys.executable}\n{source}")
        command.chmod(0o755)

    def respond(self, content):
        """Set the response of the SSH double."""
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        (self.base / "response").write_bytes(content)

    def command(self, *selections, host="root@router1.example.net", **options):
        """Build the command line of the helper."""
        vault_id = options.get("vault_id", f"migration@{self.password}")
        command = [sys.executable, str(HELPER), "--host", host]
        command += ["--vault-id", vault_id]
        command += ["--output", str(options.get("output", self.output))]
        for selection in selections:
            command += ["--select", selection]
        return command

    def run_helper(self, *selections, environment=None, **options):
        """Run the helper and check that no value leaked."""
        result = subprocess.run(
            self.command(*(selections or [WIFI]), **options),
            env={**self.environment, **(environment or {})},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assert_no_leak(result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("\x1b", result.stderr)
        self.assertEqual(result.stdout, "")
        return result

    def assert_no_leak(self, text):
        """Search the output and every file except the doubles' input."""
        self.assertNotIn(MARKER, text)
        for path in self.base.rglob("*"):
            if path.is_file() and path != self.base / "response":
                self.assertNotIn(MARKER.encode(), path.read_bytes(), path)

    def calls(self, name):
        """Return the recorded calls of one double."""
        log = self.base / "calls.jsonl"
        if not log.exists():
            return []
        entries = map(json.loads, log.read_text().splitlines())
        return [entry for entry in entries if entry[0][0].endswith(name)]

    def assert_failed(self, result, message, contacted=True):
        """Require a clean failure without any new file."""
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertNotIn("internal error", result.stderr)
        self.assertEqual(list(self.private.iterdir()), [])
        self.assertEqual(bool(self.calls("/ssh")), contacted)


class ArgumentTests(HandoffCase):
    """Everything here must fail before the router is contacted."""

    def test_arguments_are_required(self):
        for name in ("--host", "--vault-id", "--output", "--select"):
            command = self.command(WIFI)
            position = command.index(name)
            del command[position : position + 2]
            result = subprocess.run(
                command, env=self.environment, capture_output=True, check=False
            )
            self.assertEqual(result.returncode, 2, name)
        self.assertEqual(self.calls("/ssh"), [])

    def test_invalid_selections(self):
        peer = "wireguard-preshared-key:network."
        for selection in (
            "all",
            "wifi-psk:all",
            "wifi-psk:wireless",
            "wifi-psk:wireless.default_radio0",
            "wireless.default_radio0.key",
            "unknown:wireless.default_radio0.key",
            "wifi-psk:wireless.@wifi-iface[0].key",
            "wifi-psk:wireless.@wifi-iface[-1].key",
            "wifi-psk:wireless.default-radio0.key",
            "wifi-psk:wireless.default_radio0.key\n",
            "wifi-psk:wireless.*.key",
            "wifi-psk:../shadow.a.key",
            peer + "@wireguard_wg0[public_key=EXAMPLE].preshared_key",
            peer + '@wireguard_wg0[public_key=""].preshared_key',
            peer + '@wireguard_wg0[public_key="\\x"].preshared_key',
            peer + '@wireguard_wg0[public_key="\\ud800"].preshared_key',
            peer + '@wireguard_wg0[public_key="a"b"].preshared_key',
            peer + f'@wireguard_wg0[preshared_key="{MARKER}"].public_key',
            f'wifi-psk:wireless.@wifi-iface[key="{MARKER}"].key',
            f'wifi-psk:wireless.@wifi-iface[key1="{MARKER}"].key',
            f'password:rpcd.@login[Password="{MARKER}"].username',
        ):
            with self.subTest(selection=selection):
                self.assert_failed(
                    self.run_helper(selection), "selection 1", False
                )

    def test_duplicate_selections(self):
        escaped = PEER.replace("EXAMPLE", "\\u0045XAMPLE")
        other = WIFI.replace("wifi-psk", "other")
        for pair in ((WIFI, other), (PEER, escaped)):
            self.assert_failed(self.run_helper(*pair), "names a setting", False)

    def test_invalid_hosts(self):
        for host in (
            "",
            "root@",
            "@router1",
            "-oProxyCommand=id",
            "-v@router1",
            "root@-v",
            "router1;id",
            "$(id)",
            "router 1",
            "router1\n",
            "ssh://router1",
            "a@b@router1",
        ):
            with self.subTest(host=host):
                command = self.command(WIFI)
                command[2:4] = [f"--host={host}"]
                result = subprocess.run(
                    command,
                    env=self.environment,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assert_failed(result, "invalid", False)

    def test_vault_identity(self):
        for vault_id in (
            str(self.password),
            f"@{self.password}",
            f"a;b@{self.password}",
            "migration@prompt",
            f"migration@{self.base}/missing",
        ):
            with self.subTest(vault_id=vault_id):
                self.assert_failed(
                    self.run_helper(vault_id=vault_id), "Vault", False
                )
        self.assert_failed(
            self.run_helper(environment={"TEST_VAULT": "password"}),
            "ansible-vault encrypt failed",
            False,
        )

    def test_unsafe_destinations(self):
        linked = self.base / "linked"
        linked.symlink_to(self.private)
        self.assert_failed(
            self.run_helper(output=linked / "file"), "symlink", False
        )
        self.assert_failed(
            self.run_helper(output=f"{linked}/./file"), "symlink", False
        )
        self.assert_failed(
            self.run_helper(output=self.private / "missing/file"),
            "does not exist",
            False,
        )
        self.assert_failed(self.run_helper(output="/"), "name a file", False)
        for mode in (0o750, 0o701):
            self.private.chmod(mode)
            self.assert_failed(self.run_helper(), "group", False)
        self.private.chmod(0o700)
        if os.geteuid() == 0:
            os.chown(self.private, 12345, -1)
            self.assert_failed(self.run_helper(), "another user", False)
            os.chown(self.private, 0, -1)
        for create in (Path.mkdir, Path.touch):
            marker = self.base / ".git"
            create(marker)
            self.assert_failed(self.run_helper(), "Git work tree", False)
            marker.rmdir() if marker.is_dir() else marker.unlink()

    def test_existing_destinations(self):
        self.output.write_text("other")
        result = self.run_helper()
        self.assertEqual(result.returncode, 1)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(self.output.read_text(), "other")
        self.output.unlink()
        self.output.symlink_to(self.base / "missing")
        self.assertIn("already exists", self.run_helper().stderr)
        self.assertFalse((self.base / "missing").exists())
        self.assertEqual(self.calls("/ssh"), [])

    def test_constants_follow_the_bundle_schema(self):
        schema = json.loads(SCHEMA.read_text())
        found = []

        def walk(node, key=None):
            if isinstance(node, dict):
                if key == "kind" and "wifi-psk" in node.get("enum", []):
                    found.append(tuple(node["enum"]))
                if "wep_key" in str(node.get("pattern")):
                    found.append(node["pattern"])
                for name, child in node.items():
                    walk(child, name)
            elif isinstance(node, list):
                for child in node:
                    walk(child)

        walk(schema)
        self.assertEqual(
            set(found), {common.SECRET_KINDS, common.CREDENTIAL_OPTION}
        )

    def test_discovery_does_not_know_the_handoff(self):
        for script in SCRIPTS.glob("owrt-extra*.sh"):
            self.assertNotIn("handoff", script.read_text())


class TransferTests(HandoffCase):
    """Exercise the control-host side with a scripted router."""

    def decrypted(self):
        """Decode the output of the Vault double."""
        content = self.output.read_bytes().split(b"\n", 1)[1]
        return bytes.fromhex(content.decode())

    def run_leaky(self, *selections):
        """Run with the double, whose 'ciphertext' is only hex-encoded."""
        result = self.run_helper(*selections)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_document(self):
        values = [f"{MARKER} {{{{ x }}}}\n\"'$()`\u00e4", [MARKER, "1", MARKER]]
        answer = response(*values)
        answer["items"][1]["type"] = "wireguard_wg0"
        self.respond(answer)
        result = self.run_leaky(WIFI, PEER)
        plaintext = self.decrypted()
        self.assertEqual(len(plaintext) % common.PADDING, 0)
        document = json.loads(plaintext)
        common.validate_document(document)
        self.assertEqual(document["source"]["host"], "router1.example.net")
        self.assertEqual(
            document["items"],
            [
                {
                    "kind": "wifi-psk",
                    "config": "wireless",
                    "section": {"type": "wifi-iface", "name": "default_radio0"},
                    "option": "key",
                    "value": values[0],
                },
                {
                    "kind": "wireguard-preshared-key",
                    "config": "network",
                    "section": {
                        "type": "wireguard_wg0",
                        "match": {"option": "public_key", "value": "EXAMPLE="},
                    },
                    "option": "preshared_key",
                    "value": values[1],
                },
            ],
        )
        self.assertEqual(self.output.stat().st_mode & 0o7777, 0o600)
        self.assertEqual(self.output.stat().st_nlink, 1)
        self.assertEqual(list(self.private.iterdir()), [self.output])
        self.assertIn(f"selection: {WIFI}", result.stderr)
        self.assertIn("network.@wireguard_wg0[public_key]", result.stderr)
        self.assertNotIn("EXAMPLE=", result.stderr)
        self.assertIn("success", result.stderr)

    def test_commands(self):
        self.run_leaky()
        ((ssh, _environment),) = self.calls("/ssh")
        self.assertEqual(
            ssh[-3:], ["--", "root@router1.example.net", "ucode -"]
        )
        for option in (
            "StrictHostKeyChecking=yes",
            "BatchMode=yes",
            "ControlPath=none",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
            "ForwardX11=no",
            "PermitLocalCommand=no",
        ):
            self.assertIn(option, ssh)
        for arguments, environment in self.calls("/ansible-vault"):
            self.assertIn(f"migration@{self.password}", arguments)
            self.assertNotIn("ANSIBLE_DEBUG", environment)

    def test_size_does_not_reveal_the_length(self):
        sizes = set()
        for value in ("x", "x" * 2000):
            self.respond(response(value))
            self.run_leaky()
            sizes.add(self.output.stat().st_size)
            self.output.unlink()
        self.assertEqual(len(sizes), 1)

    def test_hostile_responses(self):
        good = json.dumps(response(MARKER))
        for content in (
            b"",
            good[:-1].encode(),
            (good + good).encode(),
            (good + "x").encode(),
            b'{"items":[{"type":"wifi-iface","value":"' + b'\xff"}]}',
            good.replace('"value"', '"value": "a", "value"').encode(),
            b"[" * 100000,
            [],
            {},
            {"items": {}},
            {"items": []},
            {"items": [None]},
            {**response(MARKER), "extra": MARKER},
            response(MARKER, MARKER),
            response(None),
            response(""),
            response([]),
            response(["a", ""]),
            response(5),
            response(True),
            response({"a": MARKER}),
            response("\ud800"),
            response(MARKER, kind="\x1b[31m"),
            response(MARKER, kind=None),
            {"items": [{"type": "a", "value": "b", "name": MARKER}]},
            {"error": MARKER, "index": 0},
            {"error": "staged", "index": 1},
            {"error": "staged", "index": -1},
            {"error": "staged", "index": False},
            {"error": ["staged"], "index": 0},
            {"error": "staged"},
        ):
            with self.subTest(content=str(content)[:60]):
                self.respond(content)
                self.assert_failed(self.run_helper(), "unexpected response")
        answer = response(MARKER, kind="other")
        self.respond(answer)
        self.assert_failed(self.run_helper(PEER), "unexpected response")

    def test_oversized_response(self):
        self.respond(response(MARKER * 60000))
        self.assert_failed(self.run_helper(), "too much data")

    def test_remote_errors_name_the_setting(self):
        for code, message in handoff.ROUTER_ERRORS.items():
            self.respond({"error": code, "index": 0})
            self.assert_failed(
                self.run_helper(), f"wireless.default_radio0.key: {message}"
            )

    def test_exit_status(self):
        for status in ("1", "127", "255"):
            self.assert_failed(
                self.run_helper(environment={"TEST_SSH_STATUS": status}),
                f"status {status}",
            )

    def test_missing_program(self):
        (self.bin / "ssh").unlink()
        self.assert_failed(
            self.run_helper(environment={"PATH": str(self.bin)}),
            "could not be started",
            False,
        )

    def test_time_limit(self):
        with mock.patch.dict(
            os.environ, {**self.environment, "TEST_SLEEP_SSH": "1"}
        ), mock.patch.object(handoff, "READ_TIMEOUT", 0.5):
            selection = handoff.parse_selection(WIFI, 1)
            with self.assertRaisesRegex(common.Failure, "time limit"):
                handoff.read_router("router1", [selection])

    def test_encryption_failures(self):
        for mode, message in (
            ("encrypt", "ansible-vault encrypt failed"),
            ("corrupt", "could not be verified"),
        ):
            self.assert_failed(
                self.run_helper(environment={"TEST_VAULT": mode}), message
            )
        # The constant test string already reveals a wrong header.
        (self.base / "calls.jsonl").unlink()
        self.assert_failed(
            self.run_helper(environment={"TEST_VAULT": "header"}),
            "unexpected output",
            False,
        )

    def test_destination_created_during_transfer(self):
        result = self.run_helper(environment={"TEST_CREATE": str(self.output)})
        self.assertEqual(result.returncode, 1)
        self.assertIn("in the meantime", result.stderr)
        self.assertEqual(self.output.read_text(), "other")
        self.assertEqual(list(self.private.iterdir()), [self.output])

    def test_signals(self):
        for number in common.SIGNALS:
            for extra in ({"TEST_SLEEP_SSH": "1"}, {"TEST_VAULT": "sleep"}):
                with self.subTest(number=number, extra=extra):
                    sleeping = self.base / "sleeping"
                    sleeping.unlink(missing_ok=True)
                    process = subprocess.Popen(
                        self.command(WIFI),
                        env={**self.environment, **extra},
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    for _attempt in range(500):
                        if sleeping.exists():
                            break
                        time.sleep(0.02)
                    started = time.monotonic()
                    process.send_signal(number)
                    _output, errors = process.communicate(timeout=20)
                    self.assertLess(time.monotonic() - started, 10)
                    self.assertEqual(process.returncode, 1)
                    self.assertIn(
                        f"interrupted by {signal.Signals(number).name}", errors
                    )
                    self.assertEqual(list(self.private.iterdir()), [])


class PublicationTests(HandoffCase):
    """Inject failures around the publication of the file."""

    def publish(self):
        """Publish test content."""
        destination = common.Destination(self.output)
        self.addCleanup(destination.close)
        return destination.publish(b"ciphertext")

    def fail_on_directory(self, real):
        """Let fsync fail for directories only."""

        def fsync(descriptor):
            if os.path.isdir(f"/proc/self/fd/{descriptor}"):
                raise OSError
            real(descriptor)

        return fsync

    def test_failures_before_publication(self):
        received = []
        for target, patch in (
            ("os.fsync", {"side_effect": OSError}),
            ("os.link", {"side_effect": PermissionError}),
        ):
            with mock.patch(target, **patch), self.assertRaisesRegex(
                common.Failure, "could not be written"
            ):
                self.publish()
            self.assertEqual(list(self.private.iterdir()), [])
        with mock.patch.object(common, "_received_signals", received):
            received.append(signal.SIGTERM)
            with self.assertRaisesRegex(common.Failure, "SIGTERM"):
                self.publish()
        self.assertEqual(list(self.private.iterdir()), [])

    def test_failures_after_publication(self):
        with mock.patch("os.unlink", side_effect=OSError):
            (warning,) = self.publish()
        self.assertIn("remains", warning)
        self.assertEqual(self.output.read_bytes(), b"ciphertext")
        for path in self.private.iterdir():
            path.unlink()
        with mock.patch("os.fsync", self.fail_on_directory(os.fsync)):
            (warning,) = self.publish()
        self.assertIn("power loss", warning)
        self.assertEqual(list(self.private.iterdir()), [self.output])

    def test_signal_after_publication(self):
        received = []
        real = os.unlink

        def unlink(*arguments, **options):
            received.append(signal.SIGTERM)
            real(*arguments, **options)

        with mock.patch.object(
            common, "_received_signals", received
        ), mock.patch("os.unlink", unlink):
            self.assertEqual(self.publish(), [])
        self.assertEqual(list(self.private.iterdir()), [self.output])

    def test_replaced_directory(self):
        destination = common.Destination(self.output)
        self.addCleanup(destination.close)
        moved = self.base / "moved"
        self.private.rename(moved)
        self.private.mkdir(mode=0o700)
        destination.publish(b"ciphertext")
        self.assertEqual(list(self.private.iterdir()), [])
        self.assertTrue((moved / self.output.name).is_file())


class DocumentTests(unittest.TestCase):
    """Cover every rule of the document contract."""

    def setUp(self):
        self.document = {
            "format": "openwrt-secret-handoff",
            "format_version": "1.0",
            "source": {
                "host": "router1.example.net",
                "read_at": "2026-01-01T12:00:00Z",
            },
            "items": [
                {
                    "kind": "wifi-psk",
                    "config": "wireless",
                    "section": {"type": "wifi-iface", "name": "default_radio0"},
                    "option": "key",
                    "value": "EXAMPLE-NOT-A-REAL-SECRET",
                },
                {
                    "kind": "wireguard-preshared-key",
                    "config": "network",
                    "section": {
                        "type": "wireguard_wg0",
                        "match": {"option": "public_key", "value": "EXAMPLE="},
                    },
                    "option": "preshared_key",
                    "value": ["EXAMPLE", "EXAMPLE"],
                },
            ],
        }

    def test_valid_document(self):
        common.validate_document(self.document)
        data = common.serialize_document(self.document)
        self.assertEqual(common.parse_json(data), self.document)

    def test_invalid_fields(self):
        item = ("items", 0)
        match = ("items", 1, "section", "match")
        for path, values in (
            (("format",), ["other", None]),
            (("format_version",), ["1.1", 1.0]),
            (("source",), [None, {}]),
            (("source", "host"), ["", "a b", "-a", None]),
            (
                ("source", "read_at"),
                ["2026-01-01", "2026-13-01T12:00:00Z", None, 1],
            ),
            (("items",), [[], {}, None, [None]]),
            ((*item, "kind"), ["unknown", None, []]),
            ((*item, "config"), ["", "a.b", "../a", None]),
            ((*item, "option"), ["", "a-b", "a\n", None]),
            ((*item, "section"), [None, {}, "a", {"type": "a"}]),
            ((*item, "section", "type"), ["", "a b", None]),
            ((*item, "section", "name"), ["", "a-b", "@a[0]", None]),
            (
                (*item, "section", "match"),
                [{"option": "ssid", "value": "a"}],
            ),
            (match, [None, {}, {"option": "a"}]),
            ((*match, "option"), ["", "a-b", None]),
            ((*match, "value"), ["", None, 1, ["a"]]),
            (
                (*item, "value"),
                ["", [], None, 1, True, {}, [""], [None], [["a"]], "\ud800"],
            ),
        ):
            for value in values:
                with self.subTest(path=path, value=value):
                    document = copy.deepcopy(self.document)
                    node = document
                    for key in path[:-1]:
                        node = node[key]
                    node[path[-1]] = value
                    with self.assertRaises(common.Failure):
                        common.validate_document(document)

    def test_missing_and_unknown_fields(self):
        paths = (
            (),
            ("source",),
            ("items", 0),
            ("items", 0, "section"),
            ("items", 1, "section"),
            ("items", 1, "section", "match"),
        )
        for path in paths:
            node = self.document
            for key in path:
                node = node[key]
            for key in [*node, None]:
                with self.subTest(path=path, key=key):
                    original = dict(node)
                    if key is None:
                        node["extra"] = "a"
                    else:
                        del node[key]
                    with self.assertRaises(common.Failure):
                        common.validate_document(self.document)
                    node.clear()
                    node.update(original)
        common.validate_document(self.document)

    def test_duplicate_settings(self):
        for index in (0, 1):
            document = copy.deepcopy(self.document)
            document["items"].append(
                {**document["items"][index], "kind": "other", "value": "b"}
            )
            with self.assertRaisesRegex(common.Failure, "duplicate"):
                common.validate_document(document)

    def test_strict_json(self):
        for data in (b"", b"{", b"{}x", b'"\xff"', b'{"a":1,"a":1}'):
            with self.subTest(data=data), self.assertRaises(common.Failure):
                common.parse_json(data)


@unittest.skipUnless(
    os.environ.get("OPENWRT_IMAGE"), "OPENWRT_IMAGE is not set"
)
class RouterTests(HandoffCase):
    """Use SSH, UCI and Ansible Vault for real."""

    @classmethod
    def setUpClass(cls):
        keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(keys.cleanup)
        cls.keys = Path(keys.name)
        cls.ssh = shutil.which("ssh")
        cls.vault = shutil.which("ansible-vault")
        for name in ("client", "wrong"):
            cls.execute(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f"]
                + [str(cls.keys / name)]
            )
        cls.container = cls.execute(
            ["docker", "run", "-d", "--tmpfs", "/tmp:mode=1777"]
            + ["--entrypoint", "sleep", os.environ["OPENWRT_IMAGE"], "3600"]
        ).strip()
        cls.addClassCleanup(
            cls.execute, ["docker", "rm", "-f", cls.container]
        )
        public = (cls.keys / "client.pub").read_text()
        cls.router(
            "umask 077; mkdir -p /etc/dropbear\n"
            "key=/etc/dropbear/dropbear_ed25519_host_key\n"
            "rm -f $key; dropbearkey -t ed25519 -f $key >/dev/null 2>&1\n"
            f"echo '{public.strip()}' > /etc/dropbear/authorized_keys\n"
            "dropbear -r $key -p 22\n"
            "mkdir /tmp/original; cp /etc/config/* /tmp/original\n"
        )
        cls.address = cls.execute(
            ["docker", "inspect", cls.container, "--format"]
            + ["{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"]
        ).strip()
        cls.host_key = cls.router(
            "dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key"
            " | grep ^ssh-"
        ).split()[:2]

    @staticmethod
    def execute(command, **options):
        """Run a command of the test setup."""
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            check=True,
            text=True,
            timeout=120,
            **options,
        ).stdout

    @classmethod
    def router(cls, script):
        """Run a shell script on the router without SSH."""
        return cls.execute(
            ["docker", "exec", "-i", cls.container, "sh", "-se"], input=script
        )

    def setUp(self):
        super().setUp()
        (self.base / "response").unlink()
        config = self.base / "ssh_config"
        # The helper must override the weak settings.
        config.write_text(
            textwrap.dedent(f"""\
            Host *
              IdentityFile {self.keys / "client"}
              IdentitiesOnly yes
              UserKnownHostsFile {self.base / "known_hosts"}
              GlobalKnownHostsFile /dev/null
              StrictHostKeyChecking no
              ForwardAgent yes
            """)
        )
        self.trust(self.host_key)
        self.add_command(
            "ssh",
            f"{RECORD}os.execv({self.ssh!r}, "
            f"['ssh', '-F', {str(config)!r}, *sys.argv[1:]])\n",
        )
        self.add_command(
            "ansible-vault",
            f"{RECORD}os.execv({self.vault!r}, "
            "['ansible-vault', *sys.argv[1:]])\n",
        )
        self.target = f"root@{self.address}"
        self.router(
            "rm -rf /tmp/.uci /var/run/uci; cp /tmp/original/* /etc/config/"
        )
        self.router(
            "cat > /etc/config/handoff <<'EOF'\n"
            "config plain 'named'\n"
            f"\toption key '{MARKER}'\n"
            f"\toption special '{SPECIAL}'\n"
            f"\tlist many '{MARKER} b'\n"
            f"\tlist many '{MARKER} a'\n"
            f"\tlist many '{MARKER} b'\n"
            f"\tlist single '{MARKER}'\n"
            "\toption empty ''\n"
            "config peer\n"
            "\toption public_key 'A=\"]'\n"
            "\toption other 'x'\n"
            f"\toption preshared_key '{MARKER} peer'\n"
            "config peer\n"
            "\toption public_key 'B='\n"
            "\tlist label 'L'\n"
            f"\toption preshared_key '{MARKER}'\n"
            "config peer\n"
            "\toption public_key 'B='\n"
            f"\toption preshared_key '{MARKER}'\n"
            "config peer 'known'\n"
            "\toption public_key 'C='\n"
            f"\toption preshared_key '{MARKER}'\n"
            "EOF\n"
        )

    def trust(self, key):
        """Write the known host key."""
        (self.base / "known_hosts").write_text(
            f"{self.address} {' '.join(key)}\n"
        )

    def export(self, *selections):
        """Run the helper against the router."""
        return self.run_helper(*selections, host=self.target)

    def test_values_arrive_unchanged(self):
        checksum = "cat /etc/config/* | sha256sum; ls -A /tmp"
        before = self.router(checksum)
        result = self.export(
            "password:handoff.named.special",
            "password:handoff.named.many",
            "token:handoff.named.single",
            "wireguard-preshared-key:"
            'handoff.@peer[public_key="A=\\"]"].preshared_key',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        plaintext = self.execute(
            ["ansible-vault", "decrypt", "--vault-id"]
            + [f"migration@{self.password}", "--output", "-"]
            + [str(self.output)]
        )
        document = json.loads(plaintext)
        common.validate_document(document)
        self.assertEqual(
            [item["value"] for item in document["items"]],
            [
                SPECIAL,
                [f"{MARKER} b", f"{MARKER} a", f"{MARKER} b"],
                [MARKER],
                f"{MARKER} peer",
            ],
        )
        self.assertEqual(document["source"]["host"], self.address)
        self.assertEqual(
            self.router(
                "for fs in / /tmp; do find $fs -xdev -type f "
                "! -path '/etc/config/*' "
                f"-exec grep -lF {MARKER} {{}} + || true; done"
            ),
            "",
        )
        self.assertEqual(self.router(checksum), before)

    def test_rejected_settings(self):
        name = self.router(
            "uci -X show handoff | "
            "sed -n 's/^handoff\\.\\(cfg[^.]*\\)=.*/\\1/p'"
        ).split()[0]
        errors = handoff.ROUTER_ERRORS
        for setting, code in (
            ("nofile.a.b", "unreadable"),
            ("handoff.missing.key", "no-section"),
            ("handoff.named.missing", "no-value"),
            ("handoff.named.empty", "no-value"),
            (f"handoff.{name}.preshared_key", "generated-name"),
            ('handoff.@peer[public_key="Z="].preshared_key', "no-section"),
            ('handoff.@peer[public_key="B="].preshared_key', "ambiguous"),
            ('handoff.@peer[public_key="C="].preshared_key', "named-section"),
            ('handoff.@peer[label="L"].preshared_key', "no-section"),
        ):
            with self.subTest(setting=setting):
                self.assert_failed(
                    self.export(f"password:{setting}"), errors[code]
                )
        self.assert_failed(
            self.export(
                'password:handoff.@peer[public_key="A=\\"]"].preshared_key',
                'password:handoff.@peer[other="x"].preshared_key',
            ),
            errors["duplicate"],
        )

    def test_unstable_configuration(self):
        errors = handoff.ROUTER_ERRORS
        setting = "password:handoff.named.key"
        self.router("uci set handoff.named.other=x")
        self.assert_failed(self.export(setting), errors["staged"])
        self.router("uci revert handoff; mkdir -p /var/run/uci")
        self.router("echo > /var/run/uci/handoff")
        self.assert_failed(self.export(setting), errors["override"])
        self.router("rm -r /var/run/uci")
        self.router("echo \"config a 'b\" > /etc/config/bad")
        self.assert_failed(
            self.export("password:bad.b.c"), errors["unreadable"]
        )
        self.router("rm /etc/config/bad")

        # Change the configuration after the values have been read.
        marker = "/* Detect changes"
        self.assertEqual(handoff.ROUTER_PROGRAM.count(marker), 1)
        selection = handoff.parse_selection(setting, 1)
        for command, code in (
            ("uci set handoff.named.key=x", "staged"),
            ("uci set handoff.named.key=y; uci commit handoff", "changed"),
        ):
            program = handoff.ROUTER_PROGRAM.replace(
                marker, f"system('{command}');\n{marker}"
            )
            self.router("uci revert handoff")
            with mock.patch.dict(
                os.environ, self.environment
            ), mock.patch.object(handoff, "ROUTER_PROGRAM", program):
                data = handoff.read_router(self.target, [selection])
            self.assertEqual(json.loads(data), {"error": code, "index": 0})

    def test_host_keys(self):
        setting = "password:handoff.named.key"
        (self.base / "known_hosts").write_text("")
        self.assert_failed(self.export(setting), "status 255")
        self.assertEqual((self.base / "known_hosts").read_text(), "")
        self.trust((self.keys / "wrong.pub").read_text().split()[:2])
        self.assert_failed(self.export(setting), "status 255")


if __name__ == "__main__":
    unittest.main()
