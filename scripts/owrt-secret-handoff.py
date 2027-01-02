"""Copy selected UCI secrets from a router into an Ansible Vault file.

Runs on the control host. See docs/state-discovery/secret-handoff.md.
"""

import argparse
import json
import re
import sys
import time

# Keep the repository free of __pycache__ directories.
sys.dont_write_bytecode = True

from owrt_secret_common import (
    CREDENTIAL_OPTION,
    DOCUMENT_FORMAT,
    DOCUMENT_VERSION,
    HOST_NAME,
    MAX_RESPONSE,
    PACKAGE_NAME,
    SECRET_KINDS,
    Destination,
    Failure,
    Vault,
    is_secret_value,
    parse_json,
    prepare_process,
    printable,
    run_child,
    serialize_document,
    setting_identity,
)

CONNECT_TIMEOUT = 15
READ_TIMEOUT = 60

USER_NAME = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*")
SELECTION = re.compile(
    r"(?P<kind>[a-z-]+):(?P<config>[A-Za-z0-9_-]+)\."
    r"(?:(?P<name>[A-Za-z0-9_]+)"
    r"|@(?P<type>[A-Za-z0-9_-]+)\[(?P<match_option>[A-Za-z0-9_]+)="
    r'(?P<match_value>"(?:[^"\\]|\\.)*")\])'
    r"\.(?P<option>[A-Za-z0-9_]+)"
)

# Read-only program for the router. SELECTIONS becomes one JSON literal.
ROUTER_PROGRAM = """\
import { lstat, readfile } from 'fs';
import { cursor } from 'uci';

const selections = SELECTIONS;
const packages = {};
const seen = {};

function fail(code, index) {
	printf("%J\\n", { error: code, index });
	exit(0);
}

function check_state(config, index) {
	if (lstat('/var/run/uci/' + config))
		fail('override', index);
	/* A new cursor sees changes that were staged after an earlier load. */
	const changes = cursor().changes(config);
	if (changes == null)
		fail('unreadable', index);
	if (length(changes[config]))
		fail('staged', index);
}

function read_config(config, index) {
	const content = readfile('/etc/config/' + config);
	if (content == null)
		fail('unreadable', index);
	return content;
}

function find_section(uci, selection, index) {
	const wanted = selection.section;
	if (wanted.name) {
		const section = uci.get_all(selection.config, wanted.name);
		if (!section)
			fail('no-section', index);
		if (section['.anonymous'])
			fail('generated-name', index);
		return section;
	}
	const found = [];
	uci.foreach(selection.config, wanted.type, (section) => {
		const value = section[wanted.match.option];
		if (type(value) == 'string' && value === wanted.match.value)
			push(found, section);
	});
	if (length(found) != 1)
		fail(length(found) ? 'ambiguous' : 'no-section', index);
	if (!found[0]['.anonymous'])
		fail('named-section', index);
	return found[0];
}

for (let index, selection in selections)
	if (!(selection.config in packages))
		packages[selection.config] = {
			index, content: read_config(selection.config, index)
		};

for (let config, entry in packages)
	check_state(config, entry.index);

const uci = cursor();
for (let config, entry in packages)
	if (!uci.load(config))
		fail('unreadable', entry.index);

const items = [];
for (let index, selection in selections) {
	const section = find_section(uci, selection, index);
	const path = join('.', [
		selection.config, section['.name'], selection.option
	]);
	if (path in seen)
		fail('duplicate', index);
	seen[path] = true;
	const value = section[selection.option];
	if (value == null || !length(value))
		fail('no-value', index);
	push(items, { type: section['.type'], value });
}

/* Detect changes that happened during the read. */
for (let config, entry in packages) {
	check_state(config, entry.index);
	if (read_config(config, entry.index) !== entry.content)
		fail('changed', entry.index);
}

printf("%J\\n", { items });
"""

ROUTER_ERRORS = {
    "override": "an override in /var/run/uci hides the configuration",
    "unreadable": "the configuration package cannot be read",
    "staged": "the configuration package has staged changes",
    "changed": "the configuration package changed during the read",
    "no-section": "no matching section",
    "ambiguous": "several sections match",
    "generated-name": "the section is anonymous; select it by a match value",
    "named-section": "the section has a name; select it by that name",
    "duplicate": "another selection names the same setting",
    "no-value": "the option has no value",
}


def parse_host(target):
    """Check [USER@]HOST and return the host."""
    user, separator, host = target.rpartition("@")
    if separator and not USER_NAME.fullmatch(user):
        raise Failure("invalid user name")
    if not HOST_NAME.fullmatch(host):
        raise Failure("invalid host name")
    return host


def parse_selection(text, number):
    """Turn one --select argument into the setting it names."""
    match = SELECTION.fullmatch(text)
    if not match:
        raise Failure(
            f"selection {number} is not KIND:CONFIG.SECTION.OPTION or "
            'KIND:CONFIG.@TYPE[MATCH_OPTION="MATCH_VALUE"].OPTION'
        )
    if match["kind"] not in SECRET_KINDS:
        raise Failure(
            f"selection {number} needs one of these kinds: "
            + ", ".join(SECRET_KINDS)
        )
    if match["name"]:
        section = {"name": match["name"]}
    else:
        option = match["match_option"]
        # Wi-Fi uses key and key1 to key4 for passphrases and WEP keys.
        if re.fullmatch("key[0-9]*", option.lower()) or re.search(
            CREDENTIAL_OPTION, option.lower()
        ):
            raise Failure(
                f"selection {number} matches by {option}, which can hold a "
                "secret; match values are visible in the process list"
            )
        try:
            value = json.loads(match["match_value"])
            value.encode("utf-8")
        except ValueError:
            raise Failure(
                f"the match value of selection {number} is not a JSON string"
            ) from None
        if not value:
            raise Failure(f"the match value of selection {number} is empty")
        section = {
            "type": match["type"],
            "match": {"option": option, "value": value},
        }
    return {
        "kind": match["kind"],
        "config": match["config"],
        "section": section,
        "option": match["option"],
    }


def describe(selection):
    """Name a selection without its match value."""
    section = selection["section"]
    name = section.get("name")
    if name is None:
        name = f"@{section['type']}[{section['match']['option']}]"
    return (
        f"{selection['kind']}:{selection['config']}.{name}"
        f".{selection['option']}"
    )


def read_router(target, selections):
    """Run the program on the router and return its raw response."""
    requests = [
        {name: selection[name] for name in ("config", "section", "option")}
        for selection in selections
    ]
    program = ROUTER_PROGRAM.replace("SELECTIONS", json.dumps(requests), 1)
    options = (
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "ControlPath=none",
        "ClearAllForwardings=yes",
        "ForwardAgent=no",
        "ForwardX11=no",
        "PermitLocalCommand=no",
        f"ConnectTimeout={CONNECT_TIMEOUT}",
    )
    command = ["ssh", "-T"]
    for option in options:
        command += ["-o", option]
    status, output = run_child(
        "ssh",
        [*command, "--", target, "ucode -"],
        program.encode("ascii"),
        MAX_RESPONSE,
        READ_TIMEOUT,
    )
    if status == 255:
        raise Failure(
            "ssh failed with status 255 (connection, host key or login); "
            "run ssh directly to see the reason"
        )
    if status != 0:
        raise Failure(f"the program on the router failed with status {status}")
    return output


def evaluate_response(data, selections):
    """Check the untrusted response and return the handoff items."""
    unexpected = Failure("the router sent an unexpected response")
    try:
        response = parse_json(data)
    except Failure:
        raise unexpected from None
    if not isinstance(response, dict):
        raise unexpected
    if response.keys() == {"error", "index"}:
        code, index = response["error"], response["index"]
        if (
            not isinstance(code, str)
            or code not in ROUTER_ERRORS
            or type(index) is not int
            or not 0 <= index < len(selections)
        ):
            raise unexpected
        raise Failure(f"{describe(selections[index])}: {ROUTER_ERRORS[code]}")
    if response.keys() != {"items"}:
        raise unexpected
    received = response["items"]
    if not isinstance(received, list) or len(received) != len(selections):
        raise unexpected
    items = []
    for selection, entry in zip(selections, received):
        if (
            not isinstance(entry, dict)
            or entry.keys() != {"type", "value"}
            or not isinstance(entry["type"], str)
            or not PACKAGE_NAME.fullmatch(entry["type"])
            or not is_secret_value(entry["value"])
        ):
            raise unexpected
        section = selection["section"]
        if section.get("type", entry["type"]) != entry["type"]:
            raise unexpected
        items.append(
            {
                "kind": selection["kind"],
                "config": selection["config"],
                "section": {**section, "type": entry["type"]},
                "option": selection["option"],
                "value": entry["value"],
            }
        )
    return items


def utc_now():
    """Return the current time in the format of the document."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def export(arguments, log):
    """Perform the handoff. Failures before publication leave no file."""
    host = parse_host(arguments.host)
    selections = []
    for number, text in enumerate(arguments.select, 1):
        selection = parse_selection(text, number)
        if setting_identity(selection) in map(setting_identity, selections):
            raise Failure(f"selection {number} names a setting twice")
        selections.append(selection)
    vault = Vault(arguments.vault_id)
    destination = Destination(arguments.output)
    try:
        log(f"host: {host}")
        for selection in selections:
            log(f"selection: {describe(selection)}")
        log(f"destination: {printable(arguments.output)}")
        vault.encrypt(b"openwrt-secret-handoff test")
        response = read_router(arguments.host, selections)
        document = {
            "format": DOCUMENT_FORMAT,
            "format_version": DOCUMENT_VERSION,
            "source": {"host": host, "read_at": utc_now()},
            "items": evaluate_response(response, selections),
        }
        plaintext = serialize_document(document)
        ciphertext = vault.encrypt(plaintext)
        if vault.decrypt(ciphertext) != plaintext:
            raise Failure("the encrypted document could not be verified")
        return destination.publish(ciphertext)
    finally:
        destination.close()


def parse_arguments(arguments):
    """Parse the command line. Nothing has a default."""
    parser = argparse.ArgumentParser(
        description="Copy selected UCI secrets from an OpenWrt router into "
        "a new file encrypted with Ansible Vault.",
        allow_abbrev=False,
    )
    parser.add_argument("--host", required=True, metavar="[USER@]HOST")
    parser.add_argument(
        "--vault-id",
        required=True,
        metavar="LABEL@FILE",
        help="Vault identity with a password file or client script",
    )
    parser.add_argument(
        "--output",
        required=True,
        metavar="FILE",
        help="new file in a private directory outside any Git work tree",
    )
    parser.add_argument(
        "--select",
        required=True,
        action="append",
        metavar="KIND:SETTING",
        help="setting as CONFIG.SECTION.OPTION or "
        'CONFIG.@TYPE[MATCH_OPTION="MATCH_VALUE"].OPTION; repeatable. '
        "The match value must not be a secret. Kinds: "
        + ", ".join(SECRET_KINDS),
    )
    return parser.parse_args(arguments)


def write_log(message):
    """Write one audit line to standard error."""
    try:
        print(f"{utc_now()} {message}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def main():
    """Run the export and report only categories, never details."""
    arguments = parse_arguments(sys.argv[1:])
    prepare_process()
    try:
        warnings = export(arguments, write_log)
    except Failure as error:
        write_log(f"failed: {error}")
        return 1
    except Exception:
        # A traceback could contain values.
        write_log("failed: internal error")
        return 1
    for warning in warnings:
        write_log(f"warning: {warning}")
    write_log("success: the handoff file was created")
    return 0


if __name__ == "__main__":
    sys.exit(main())
