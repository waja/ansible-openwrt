"""Shared parts of the OpenWrt secret handoff tools.

The contract is documented in docs/state-discovery/secret-handoff.md.
Nothing in this module may print a value or put one into an exception.
"""

import json
import os
import re
import resource
import secrets
import selectors
import signal
import stat
import subprocess
import time
from pathlib import Path

DOCUMENT_FORMAT = "openwrt-secret-handoff"
DOCUMENT_VERSION = "1.0"
PADDING = 4096
MAX_RESPONSE = 1024 * 1024
# Ciphertext is about four times as long as the plaintext.
MAX_VAULT_OUTPUT = 8 * MAX_RESPONSE
VAULT_TIMEOUT = 120

# The kinds and the option pattern follow the discovery bundle schema;
# the tests compare them.
SECRET_KINDS = (
    "wifi-psk",
    "wireguard-private-key",
    "wireguard-preshared-key",
    "password",
    "token",
    "private-key",
    "certificate-private-key",
    "shared-secret",
    "other",
)
CREDENTIAL_OPTION = (
    r"(^|[./])(wep_key|psk|password|passwd|pass|pwd|secret|token|"
    r"private_?key|private-key|privkey|preshared[-_]key|shared_secret|"
    r"client[-_]secret|client[-_]key|access[-_]token|authorization|"
    r"credentials?|passphrase|sae[-_]password|encryption[-_]key|"
    r"signing[-_]key|shared[-_]key|api[-_]key|auth[-_]key)([0-9]+)?$"
)

# Configuration packages and section types may contain hyphens; section
# and option names may not.
PACKAGE_NAME = re.compile(r"[A-Za-z0-9_-]+")
UCI_NAME = re.compile(r"[A-Za-z0-9_]+")
HOST_NAME = re.compile(r"[A-Za-z0-9_.:][A-Za-z0-9_.:-]*")
VAULT_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
UTC_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Failure(Exception):
    """An expected failure. The message must never contain a value."""


# --- Process setup, signals and child processes ---------------------------

_received_signals = []


def prepare_process():
    """Disable core dumps and turn signals into a checked condition."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for number in SIGNALS:
        signal.signal(number, lambda num, _frame: _received_signals.append(num))


def check_signals():
    """Abort if a termination signal has arrived."""
    if _received_signals:
        name = signal.Signals(_received_signals[0]).name
        raise Failure(f"interrupted by {name}")


def run_child(name, command, data, limit, timeout, **options):
    """Pipe data through a command; return its exit status and output.

    Standard error is discarded, because it can quote input.
    """
    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **options,
        )
    except OSError:
        raise Failure(f"{name} could not be started") from None
    try:
        output = _exchange(name, child, data, limit, time.monotonic() + timeout)
        return child.returncode, output
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        child.stdout.close()
        try:
            child.stdin.close()
        except OSError:
            pass


def _exchange(name, child, data, limit, deadline):
    """Feed and read a child while watching signals, size and time."""
    output = bytearray()
    pending = memoryview(data)
    os.set_blocking(child.stdin.fileno(), False)
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdin, selectors.EVENT_WRITE)
        selector.register(child.stdout, selectors.EVENT_READ)
        while selector.get_map() or child.poll() is None:
            check_signals()
            if time.monotonic() > deadline:
                raise Failure(f"{name} exceeded the time limit")
            if not selector.get_map():
                time.sleep(0.02)
                continue
            for key, _events in selector.select(0.2):
                if key.fileobj is child.stdout:
                    chunk = os.read(child.stdout.fileno(), 65536)
                    output += chunk
                    if len(output) > limit:
                        raise Failure(f"{name} sent too much data")
                    if not chunk:
                        selector.unregister(child.stdout)
                    continue
                try:
                    pending = pending[os.write(child.stdin.fileno(), pending):]
                except BrokenPipeError:
                    pending = pending[:0]
                if not pending:
                    selector.unregister(child.stdin)
                    child.stdin.close()
    check_signals()
    return bytes(output)


# --- Ansible Vault --------------------------------------------------------


class Vault:
    """Encrypt and decrypt through pipes with one named identity."""

    def __init__(self, vault_id):
        label, separator, source = vault_id.partition("@")
        if not separator or not VAULT_LABEL.fullmatch(label):
            raise Failure("the Vault identity must have the form LABEL@FILE")
        if not os.path.isfile(source):
            raise Failure(
                "the Vault password source must be an existing file or script"
            )
        self.label = label
        self.identity = f"{label}@{os.path.abspath(source)}"
        # Ansible uses the older header without a label for "default".
        self.header = b"$ANSIBLE_VAULT;1.1;AES256\n"
        if label != "default":
            self.header = f"$ANSIBLE_VAULT;1.2;AES256;{label}\n".encode()

    def _run(self, *arguments, data):
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith("ANSIBLE_")
        }
        # Run outside the current directory to ignore its ansible.cfg.
        status, output = run_child(
            "ansible-vault",
            [
                "ansible-vault",
                *arguments,
                "--vault-id",
                self.identity,
                "--output",
                "-",
            ],
            data,
            MAX_VAULT_OUTPUT,
            VAULT_TIMEOUT,
            env=environment,
            cwd="/",
        )
        if status != 0:
            raise Failure(
                f"ansible-vault {arguments[0]} failed with status {status}"
            )
        return output

    def encrypt(self, plaintext):
        """Return ciphertext and check that it carries the right header."""
        ciphertext = self._run(
            "encrypt", "--encrypt-vault-id", self.label, data=plaintext
        )
        if not ciphertext.startswith(self.header):
            raise Failure("ansible-vault returned unexpected output")
        return ciphertext

    def decrypt(self, ciphertext):
        """Return the plaintext."""
        return self._run("decrypt", data=ciphertext)


# --- Handoff document -----------------------------------------------------


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def parse_json(data):
    """Parse strict UTF-8 JSON without duplicate keys."""
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object
        )
    except (ValueError, RecursionError):
        raise Failure("the data is not valid JSON") from None


def _require(condition, rule):
    if not condition:
        raise Failure(f"invalid handoff document: {rule}")


def _is_text(value):
    """Accept a non-empty string that can be written as UTF-8."""
    if not isinstance(value, str) or not value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_name(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _require_keys(value, keys, where):
    _require(
        isinstance(value, dict) and value.keys() == set(keys),
        f"{where} has missing or unknown fields",
    )


def is_secret_value(value):
    """Accept a non-empty string or a non-empty list of them."""
    if isinstance(value, list):
        return bool(value) and all(_is_text(element) for element in value)
    return _is_text(value)


def setting_identity(item):
    """Return a hashable identity of the setting, without its value."""
    section = item["section"]
    if "name" in section:
        identity = ("name", section["name"])
    else:
        match = section["match"]
        identity = ("match", section["type"], match["option"], match["value"])
    return (item["config"], identity, item["option"])


def _validate_item(item, where):
    _require_keys(item, ("kind", "config", "section", "option", "value"), where)
    _require(
        isinstance(item["kind"], str) and item["kind"] in SECRET_KINDS,
        f"{where} has an unknown kind",
    )
    _require(
        _is_name(item["config"], PACKAGE_NAME)
        and _is_name(item["option"], UCI_NAME),
        f"{where} has an invalid UCI name",
    )
    section = item["section"]
    named = isinstance(section, dict) and "name" in section
    _require_keys(
        section, ("type", "name" if named else "match"), f"{where} section"
    )
    _require(
        _is_name(section["type"], PACKAGE_NAME),
        f"{where} has an invalid section type",
    )
    if named:
        _require(
            _is_name(section["name"], UCI_NAME),
            f"{where} has an invalid section name",
        )
    else:
        match = section["match"]
        _require_keys(match, ("option", "value"), f"{where} match")
        _require(
            _is_name(match["option"], UCI_NAME) and _is_text(match["value"]),
            f"{where} has an invalid match",
        )
    _require(
        is_secret_value(item["value"]), f"{where} has an invalid or empty value"
    )


def validate_document(document):
    """Check a parsed document against the complete contract."""
    _require_keys(
        document, ("format", "format_version", "source", "items"), "document"
    )
    _require(document["format"] == DOCUMENT_FORMAT, "unknown format")
    _require(
        document["format_version"] == DOCUMENT_VERSION, "unknown format version"
    )
    source = document["source"]
    _require_keys(source, ("host", "read_at"), "source")
    _require(_is_name(source["host"], HOST_NAME), "invalid source host")
    _require(_is_name(source["read_at"], UTC_TIME), "invalid read time")
    try:
        time.strptime(source["read_at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        _require(False, "invalid read time")
    items = document["items"]
    _require(isinstance(items, list) and items, "no items")
    seen = set()
    for index, item in enumerate(items, 1):
        _validate_item(item, f"item {index}")
        identity = setting_identity(item)
        _require(identity not in seen, f"item {index} is a duplicate")
        seen.add(identity)


def serialize_document(document):
    """Validate a document and return it padded to hide its exact size."""
    validate_document(document)
    data = json.dumps(document).encode("ascii")
    return data + b" " * (-len(data) % PADDING)


# --- Destination ----------------------------------------------------------


def printable(text):
    """Escape control and other unprintable characters."""
    return "".join(
        char if char.isprintable() else ascii(char)[1:-1] for char in text
    )


class Destination:
    """A new file in a private directory that stays open during the run."""

    def __init__(self, output):
        path = Path(output)
        self.name = path.name
        if self.name in ("", ".."):
            raise Failure("the destination must name a file")
        try:
            self.directory = os.open(
                path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
        except OSError:
            raise Failure(
                "the destination directory does not exist, is a symlink, "
                "or cannot be opened"
            ) from None
        try:
            self._check(path.parent)
        except OSError:
            self.close()
            raise Failure("the destination cannot be checked") from None
        except Failure:
            self.close()
            raise

    def close(self):
        """Close the directory."""
        os.close(self.directory)

    def _check(self, parent):
        opened = os.fstat(self.directory)
        if opened.st_uid != os.geteuid():
            raise Failure("the destination directory belongs to another user")
        if stat.S_IMODE(opened.st_mode) & 0o077:
            raise Failure(
                "the destination directory must not be accessible to group "
                "or others (use chmod 700)"
            )
        resolved = parent.resolve(strict=True)
        if not os.path.samestat(opened, os.stat(resolved)):
            raise Failure("the destination directory was replaced")
        for directory in (resolved, *resolved.parents):
            if os.path.lexists(directory / ".git"):
                raise Failure("the destination is inside a Git work tree")
        try:
            os.stat(self.name, dir_fd=self.directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise Failure("the destination already exists")

    def publish(self, content):
        """Create the file without replacing anything; return warnings."""
        temporary = f".owrt-secret-{secrets.token_hex(8)}.tmp"
        try:
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=self.directory,
            )
        except OSError:
            raise Failure("the temporary file could not be created") from None
        try:
            with open(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(descriptor)
            check_signals()
            os.link(
                temporary,
                self.name,
                src_dir_fd=self.directory,
                dst_dir_fd=self.directory,
                follow_symlinks=False,
            )
        except (Failure, OSError) as error:
            leftover = self._remove(temporary)
            if isinstance(error, Failure):
                message = str(error)
            elif isinstance(error, FileExistsError):
                message = "the destination was created in the meantime"
            else:
                message = "the destination could not be written"
            raise Failure("; ".join([message, *leftover])) from None
        warnings = self._remove(temporary)
        try:
            os.fsync(self.directory)
        except OSError:
            warnings.append("the file may not survive a power loss")
        return warnings

    def _remove(self, temporary):
        try:
            os.unlink(temporary, dir_fd=self.directory)
        except OSError:
            return [f"the temporary name {temporary} remains"]
        return []
