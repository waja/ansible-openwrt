# Secret handoff

**Status:** `scripts/owrt-secret-handoff.py` implements the export
([#205](https://github.com/waja/ansible-openwrt/issues/205)). The import
([#206](https://github.com/waja/ansible-openwrt/issues/206)) does not exist
yet. The export was tested against an OpenWrt 25.12 container, not against
a physical router.

The planned discovery bundle records that a setting holds a secret, but
never its value (see [metadata-only discovery][metadata-only]). The raw
files of the current discovery script can contain such values; they are
sensitive evidence and not a means of transfer. A migration to Ansible
still needs some of the values. This document defines how selected values may
travel from a router to the control host, and what must protect them.

## Usage

The control host needs Python 3, the OpenSSH client and `ansible-vault`.
The router's host key must already be in `known_hosts`, and the login must
work with a key. Create a private directory outside any Git repository,
then name every setting to export:

```sh
mkdir -m 700 ~/secret-handoff
python3 scripts/owrt-secret-handoff.py \
  --host root@router1.example.net \
  --vault-id migration@/path/to/vault-password-file \
  --output ~/secret-handoff/router1.vault \
  --select wifi-psk:wireless.default_radio0.key \
  --select 'wireguard-preshared-key:network.@wireguard_wg0[public_key="EXAMPLE="].preshared_key'
```

- `--select` takes the credential kind and the UCI option; repeat it for
  each setting. `--help` lists the kinds.
- Use the second form for sections without a name. Its match value must
  identify exactly one section and must not be a secret, because it is
  visible in the process list. A peer's public key is suitable.
- The command changes nothing on the router and never replaces a file. It
  stops without a file if anything is unclear, for example if the package
  has uncommitted changes.
- Exit status 0 means that the complete file exists. Messages go to
  standard error and contain no values.
- Delete the file once its content has been imported and verified.

## Summary

- The handoff is a separate, explicitly started operation on the control
  host. It is not an option of `owrt-extra.sh`, and discovery never starts
  it.
- It reads selected UCI options from the live router over SSH. It does not
  read them from discovery bundles, reports or raw evidence.
- Values travel only through the SSH connection, pipes and process memory.
  The operation creates no plaintext file and encrypts with Ansible Vault
  before writing anything to disk. It cannot guarantee that no other
  plaintext copy exists; see [Plaintext exposure](#plaintext-exposure).
- The result is one encrypted handoff file. It exists completely or not at
  all.
- Importing that file into the final inventory or another backend is the
  task of [#206](https://github.com/waja/ansible-openwrt/issues/206).

## Scope

The first version covers secrets stored as UCI options, such as Wi-Fi
passphrases and WireGuard private and preshared keys.

Out of scope:

- **SSH host keys and the uhttpd key.** `owrt-extra.sh -H` remains the
  separate recovery path and is not extended.
- **Other secret files**, for example OpenVPN keys. They need their own
  selection and encoding rules and a new handoff format version.
- **Password hashes** from `/etc/shadow`. Set a new password instead of
  migrating a hash.
- **Writing secrets to a router** and **rotating** them.

## Trust boundaries

```text
 router (trusted source)      |  control host (trusted destination)
                              |
 /etc/config/* --> ucode -----|--> handoff helper --> ansible-vault
                   (memory)   |    (memory)           (memory)
                              |                          |
                    SSH, host key verified               v
                              |                   encrypted file, 0600
                              |                          |
                              |                          v
                              |                   import (#206)
```

| Element | Trusted for | Not trusted for |
| --- | --- | --- |
| Router, as root | Being the origin of its own secrets | Well-formed or harmless data |
| Network between both | Nothing | Confidentiality, integrity, identity |
| Control host account | Seeing plaintext in memory | Plaintext at rest |
| Vault password source | Protecting the handoff file | Being stored beside that file |
| Discovery bundle | Naming settings and their kind | Holding values, approving an export |
| Repository, CI, issues, chat | Nothing | Handoff files, even encrypted ones |

The router and the control host account already have access to the
secrets: the router uses them, and the account has root SSH access. The
design therefore does not try to hide values from either. It prevents
additional copies and additional readers.

## Threat model

### Protected assets

The secret values, and anything that helps to guess or compare them:
password hashes, digests, fingerprints and value lengths. The list of
which secrets exist on which router is less critical, but still sensitive.

### Threats and required controls

| ID | Threat | Required control |
| --- | --- | --- |
| T1 | A normal discovery run exports values by accident | Separate command, no default selection, no "all" option |
| T2 | Someone impersonates the router or reads the traffic | SSH with strict host key checking; unknown or changed keys abort |
| T3 | Plaintext files remain on the router | The operation writes no value or script to the router's file system |
| T4 | Plaintext files remain on the control host | The helper writes only verified ciphertext to files |
| T5 | Values appear in terminal output, logs or process lists | Never print values, never pass them as arguments or environment variables |
| T6 | A dropped connection yields a truncated secret | Accept only a complete document and exit status 0 |
| T7 | An existing file is replaced, or a symlink redirects the output | Exclusive creation and publication that never replaces |
| T8 | A wrong value is exported under the right name | Exactly one matching section; abort on staged or concurrent changes |
| T9 | A compromised router sends hostile data | Parse as data only, limit the size, never evaluate or display it |
| T10 | A handoff file is committed or uploaded | Refuse destinations inside a Git work tree |
| T11 | A digest or length allows guessing | Do not emit either, in any output |
| T12 | A crafted host or selection runs a command | No local shell; fixed remote command; selections sent as data |

### Accepted risks

- Root on the router, or an attacker controlling the account on the
  control host, can read the secrets with or without this operation.
- Ciphertext is only as strong as the Vault password. A copied handoff
  file can be attacked offline.
- If a value may already have leaked, moving it safely does not help.
  Replace it.

### Plaintext exposure

Avoiding plaintext files does not mean that no plaintext copy exists. The
values pass through these places:

| Place | Protection |
| --- | --- |
| Memory of `ucode` and the SSH server, router page cache | None beyond root access; the values are already stored there |
| SSH client, helper and `ansible-vault` memory | Readable by the same account and root; the processes end with the operation |
| Pipes and kernel buffers | Not visible in the file system; not reliably erased after use |
| Swap and hibernation image | Operational: encrypt or disable them |
| Core dumps and crash reports | Partly enforced, otherwise operational |

The helper enforces the following:

- It writes no plaintext file and passes no value in arguments or
  environment variables.
- It sets its core dump size limit to 0, which its child processes
  inherit. Systems that pipe dumps to a crash handler may ignore this
  limit.
- It catches its own exceptions and reports only a category. Tracebacks
  with local variables, debug modes and error reporting services are not
  allowed.

It does not promise to erase memory, because Python and the programs it
starts cannot do this reliably. Encrypted swap, the configuration of crash
handlers, and a control host without untrusted administrators remain the
operator's responsibility.

## Choice of mechanism

| Option | Result |
| --- | --- |
| Control-host helper: SSH output piped into `ansible-vault` | **Chosen** |
| Ansible playbook with `no_log` | Rejected: plaintext can reach the disk and debug output |
| Copy a plaintext file with `scp`, then encrypt | Rejected: plaintext at rest on both systems |
| Encrypt on the router | Rejected: needs an extra package, and the router already holds the plaintext |
| Extract values from raw evidence | Rejected: turns evidence into a payload and can be outdated |

A playbook would be the more familiar interface, so this was tested with
dummy values on Ansible Core 2.22.1 (see [Verified
behavior](#verified-behavior)). `no_log` did hide the value, even with
`-vvvvv`. However, `ANSIBLE_DEBUG=1` printed it despite `no_log`, and
passing the value to a local module stored it in plaintext in Ansible's
temporary directory. A helper that owns the whole path from SSH to
ciphertext avoids both.

## Operation

This section explains the behavior behind [Usage](#usage).

### Authorization and selection

- Running the command is the opt-in. Host, destination, Vault identity and
  every single setting must be named. None of them has a default.
- Each selection consists of a credential kind and a UCI option. The kind
  uses the `secret.kind` vocabulary from the
  [bundle format](architecture.md#bundle-format). It is stated explicitly
  because an option called `key` can also hold a public key.
- A discovery finding can supply the selection, since `subject.identifier`
  already has the same form for named sections. The finding itself does
  not authorize the export. Because no tool writes bundles yet, the helper
  must not require one.

Exactly two selection forms are valid:

```text
KIND:CONFIG.SECTION.OPTION
KIND:CONFIG.@TYPE[MATCH_OPTION="MATCH_VALUE"].OPTION
```

`CONFIG` and `TYPE` consist of letters, digits, underscores and hyphens;
`SECTION`, `OPTION` and `MATCH_OPTION` of letters, digits and underscores.
`MATCH_VALUE` is a JSON string, so that quotes and brackets in it are
unambiguous. Anything else is refused before the router is contacted, as
is selecting the same setting twice.

The router-side program resolves each selection as follows:

- **Named section:** the section must exist and must not be anonymous.
  This check is necessary because UCI also accepts generated names such as
  `cfg0196fc`, which can later belong to another section.
- **Anonymous section:** the program checks all sections of the type.
  Exactly one, which must be anonymous, may have `MATCH_OPTION` with
  exactly this string value. No match and several matches both abort; the
  program never picks the first one. List options do not match.
- Positional indexes such as `@wifi-iface[0]` are refused.
- Two selections that resolve to the same option, for example through
  different match options, abort.

`MATCH_VALUE` appears in the local process list, and possibly in the shell
history. It must not be a secret, so the helper refuses a `MATCH_OPTION`
with a recognized credential name, using the bundle schema's pattern, or
named `key`, with or without a number. It cannot recognize a secret under any other name; choosing a
non-secret value remains the operator's responsibility. If a section has no
unique non-secret value, give it a name first.

### Authentication and transport

- The helper starts the installed OpenSSH client and uses the operator's
  existing key and `known_hosts` entries. It does not handle SSH
  passwords.
- It starts the client from an argument list, never through a local shell.
  The remote command is the constant `ucode -`:

  ```text
  ssh -T -o StrictHostKeyChecking=yes -o BatchMode=yes
      -o ControlPath=none -o ClearAllForwardings=yes
      -o ForwardAgent=no -o ForwardX11=no -o PermitLocalCommand=no
      -o ConnectTimeout=15
      -- [USER@]HOST "ucode -"
  ```

- `USER` and `HOST` may contain only letters, digits, dots, underscores,
  hyphens and, in `HOST`, colons. Neither may start with a hyphen. The
  helper checks this itself, because the operator's SSH configuration may
  insert the host name into a `ProxyCommand`, and older OpenSSH versions
  do not reject shell characters.
- `ControlPath=none` prevents reuse of an existing connection, whose host
  key was possibly checked under weaker rules. `-T` avoids a terminal,
  which would alter line endings.
- The operator's SSH configuration is trusted. It can still select keys,
  ports and jump hosts.
- The connection must be established within 15 seconds and the complete
  read must finish within 60 seconds. Each `ansible-vault` call may take
  two minutes.
- A new or reinstalled router fails the host key check until the operator
  has verified its key by a separate route.

### Reading on the router

- The helper sends a fixed read-only `ucode` program over standard input.
  Nothing is installed or stored on the router. `ucode` and its `uci`
  module are part of the OpenWrt 25.12 image and return strings and lists
  as JSON.
- Selections are placed in that program as one ASCII-only JSON literal,
  produced by a JSON encoder. They never become part of a shell command.
  The program must not start other commands.
- A missing option aborts the operation. UCI treats an empty option like a
  missing one, so both are reported as "no value". The helper never
  invents or changes a value.

To detect changes during the read, the program follows this order for all
affected configuration packages:

1. Read the raw content of each configuration file into memory.
2. Abort if any package has staged changes. UCI would otherwise return
   the staged value as if it were active. Also abort if a file in
   `/var/run/uci` overrides the package, because UCI then ignores the one
   in `/etc/config`.
3. Load each package once and resolve all selections from that state.
4. Repeat the checks from step 2, and compare each file with the content
   from step 1. Abort on any difference.

The comparison happens only in router memory; neither content nor a digest
is sent. `uci commit` replaces the file, so one load sees either the old or
the new version. The program takes no lock and does not retry. The operator
repeats the command when no other configuration run is active.

Two gaps remain. A staged or committed change that is made after the first
checks and completely reverted before step 4 can go unnoticed, although
step 3 may have read the changed value. A change after step 4 is not
detected either. A lock would not close these gaps, because other UCI
writers do not use it. The operator must therefore not change the
configuration during the read.

### Remote responses and errors

- The response is one JSON object: either the requested items, or an error
  code from a fixed list with the index of the affected selection. The
  helper translates the code into its own message.
- The response is decoded as strict UTF-8. Invalid UTF-8, duplicate JSON
  keys, unknown fields, wrong types and trailing data abort. A value that
  is not valid UTF-8 can therefore not be transferred; it is never
  repaired.
- Standard error of `ssh`, `ucode` and `ansible-vault` is discarded. The helper reports only which program failed
  and its exit status. `ucode`, for example, quotes source lines in its
  messages. To diagnose a connection, the operator runs `ssh` directly.

### Encryption and storage

The helper performs these steps in order:

1. Check the arguments and destination, and encrypt a constant test string
   to check the Vault password source, before contacting the router.
2. Read the complete response into memory, up to a fixed size limit of
   1 MiB.
3. Require SSH exit status 0, a valid response, and exactly the selected
   items.
4. Pad the document with trailing spaces to a multiple of 4 KiB, pipe it
   through `ansible-vault encrypt --output -` and keep the ciphertext in
   memory. Require exit status 0 and output that starts
   with the Vault header for the chosen identity.
5. Decrypt the ciphertext through another pipe and compare it with the
   padded document.
6. Write and publish the ciphertext as described below.

The helper passes `--encrypt-vault-id` explicitly, removes all `ANSIBLE_*`
variables from the environment of `ansible-vault`, and starts it outside
the current directory, so that an `ansible.cfg` there is ignored.
Otherwise, another identity or a debug setting can change the result.
The padding is necessary because the ciphertext size follows the plaintext
size. An observer of the file can then see only the approximate total size.
The Vault password must come from a file or a client script; interactive
prompts are not part of the first version.

#### Destination directory

- The helper opens the directory once, without following a symlink in the
  last path component, and performs all file operations relative to this
  open directory. Replacing the path later has no effect.
- The open directory must belong to the effective user and grant no access
  to group or others. The helper neither creates it nor changes its
  permissions.
- The resolved path must not be inside a Git work tree. This prevents
  mistakes; it is not a security boundary.

These checks exclude other unprivileged users. Root and processes of the
same user stay trusted.

#### Creating and publishing the file

1. Create a randomly named temporary file in the open directory with
   `O_CREAT`, `O_EXCL` and `O_NOFOLLOW` and mode `0600`.
2. Write the ciphertext completely and call `fsync`.
3. Create the destination as a hard link to the temporary file. This is
   atomic and fails if the name exists, including as a dangling symlink.
4. Remove the temporary name and call `fsync` on the directory.

The document counts as published after step 3. If step 4 fails, the helper
keeps the complete file, reports success with a warning, and names what
failed: a remaining temporary name, or a file that may not survive a power
loss.

A normal rename is not allowed, because it replaces an existing file. If
the file system does not support hard links, the operation aborts instead
of using a weaker method. There is no option to overwrite.

### Handoff document

The decrypted content is one UTF-8 JSON object, followed only by the
padding spaces:

```json
{
  "format": "openwrt-secret-handoff",
  "format_version": "1.0",
  "source": {
    "host": "router1.example.net",
    "read_at": "2026-01-01T12:00:00Z"
  },
  "items": [
    {
      "kind": "wifi-psk",
      "config": "wireless",
      "section": {"type": "wifi-iface", "name": "default_radio0"},
      "option": "key",
      "value": "EXAMPLE-NOT-A-REAL-SECRET"
    },
    {
      "kind": "wireguard-preshared-key",
      "config": "network",
      "section": {
        "type": "wireguard_wg0",
        "match": {"option": "public_key", "value": "EXAMPLE="}
      },
      "option": "preshared_key",
      "value": "EXAMPLE-NOT-A-REAL-SECRET"
    }
  ]
}
```

| Field | Contract |
| --- | --- |
| `format`, `format_version` | Exactly the strings shown |
| `source.host` | Host as given to the helper, without the user; informational |
| `source.read_at` | UTC time of the control host after a successful read |
| `items` | At least one item, in selection order, no setting twice |
| `kind` | A `secret.kind` value from the bundle format |
| `config`, `option` | UCI names as selected |
| `section.type` | Section type as read from the router |
| `section.name` or `section.match` | Exactly one of them, for named or anonymous sections |
| `value` | Non-empty string, or non-empty list of non-empty strings for a UCI list |

- **Strings** are kept exactly, including spaces, line breaks and case.
  Numbers and booleans do not occur; `"1"` stays a string.
- **Lists** keep their order and duplicates. A list with one element stays
  a list.
- **Empty strings, empty lists and `null`** are invalid everywhere. A
  secret without a value is a failed export, not an item.
- **All fields are required** apart from the choice between `name` and
  `match`. Unknown fields and duplicate keys are invalid.
- Consumers accept only versions they know. Any change to the fields or
  their meaning needs a new version.

For a named section, `config.name.option` equals `subject.identifier` of
the discovery finding, which links the two. There is no separate finding
ID. Anonymous sections have no stable identity in discovery either, so
their assignment needs manual review.

This document is not part of the discovery bundle and does not change its
schema. It must never be referenced as evidence there.

### Failure handling and cleanup

| Situation | Required result |
| --- | --- |
| Invalid arguments, unsafe or existing destination | Stop before contacting the router |
| Host key, login or connection failure, timeout | No output file |
| Truncated, oversized, malformed or unexpected response | No output file |
| Missing option, no unique section, staged or concurrent change | No output file; name the setting, not its value |
| Encryption or verification failure | No output file; nothing was written yet |
| Write error before publication, or destination created in the meantime | Remove the temporary file; leave the other file untouched |
| Error after publication | Keep the complete destination; success with a warning |
| `SIGINT`, `SIGTERM` or `SIGHUP` before publication | Stop child processes, remove the temporary file, exit with an error |
| The same signals after publication | Keep the complete destination, remove the temporary name |
| `SIGKILL` or power loss | A temporary file with ciphertext may remain |

There is no partial success. The helper removes only the temporary file it
created itself. It does not search for leftovers of earlier runs.

The router needs no cleanup. The operator deletes the handoff file once
the import has been verified. Deleting does not reliably erase data from
flash storage, backups or snapshots, which is one more reason why only
ciphertext may be written.

### Audit record

The helper reports to standard error: time, host, selections, destination,
and success or the failure category. For anonymous sections it names the
match option but leaves out `MATCH_VALUE`. It escapes control characters in
the destination path; the syntax rules exclude them everywhere else. It
never reports values, lengths or digests. The operator decides whether to
keep this output, which still reveals which secrets exist. No log is
written to the router. Its SSH server may record the login as usual.

## Requirements for the follow-up issues

- **[#206](https://github.com/waja/ansible-openwrt/issues/206), import:**
  - Validate the complete document against the contract above before
    writing anything.
  - Decrypt in memory only. `ansible-vault edit` is unsuitable, because it
    works on a plaintext temporary file.
  - Require the target inventory host explicitly instead of deriving it
    from `source.host`.
  - Treat values as literal data. In the test below, a value containing
    `{{ }}` was evaluated when it came from a vaulted variable file. It
    stayed literal when stored inline with `!vault` or marked `!unsafe`.
    The import must therefore encrypt each string, and each list element,
    inline with `!vault`, or write it as `!unsafe` in a vaulted file.
  - Test with the pinned Ansible version that such a value reaches the
    consuming task unchanged.
  - Keep values, lengths and digests out of logs, diffs and discovery
    bundles, also when reporting that an existing value differs.
- **[#207](https://github.com/waja/ansible-openwrt/issues/207),
  assessment:** a handoff file does not prove that a migration is
  complete. Assessment must not need to decrypt it.
- **[#208](https://github.com/waja/ansible-openwrt/issues/208),
  generation:** use only the setting identity and kind, never the value.

## Verified behavior

These observations support the choices above. They were made on 2026-12-31
with dummy values, an OpenWrt 25.12 root file system container reached
over SSH, and Ansible Core 2.22.1. No physical router was used.

| Observation | Consequence |
| --- | --- |
| `ucode` read UCI strings with quotes and `$`, and lists, unchanged | No extra package or custom quoting |
| The image has no `base64`, `openssl`, `age` or `gpg` command | Router-side encryption would need a package |
| Staged UCI changes were returned by both `uci` and `ucode` | Check `uci changes` first |
| `uci show` omitted an option with an empty value | Empty and missing are the same |
| After a dropped connection, SSH returned 255 with partial output | Check status and completeness |
| `ansible-vault encrypt` accepted truncated input with status 0 | It cannot detect a failed producer |
| `ansible-vault encrypt` silently replaced an existing output file | Let the helper create the file |
| `ansible-vault encrypt` and `decrypt` worked through pipes; a system call trace of `encrypt` showed no plaintext written to a file | Suitable for in-memory encryption |
| A second Vault identity from `ansible.cfg` or the environment made `encrypt` fail; `ANSIBLE_DEBUG=1` added text to its output | Name the identity, clean the environment, check the header |
| Selections with quotes, `$()`, backticks, `${}` and line breaks passed through `ucode` as unchanged data | A JSON literal is sufficient |
| OpenSSH 9.6 refused host names with shell characters or a leading hyphen, even after `--` | The helper's own check covers older versions |
| UCI returned an anonymous section under its generated name, marked as anonymous | Check the marker |
| Two anonymous peers with the same public key were both returned | Require exactly one match |
| `uci commit` replaced the configuration file; a cursor loaded before kept the old value, and the file comparison showed the change | One load plus comparison detects concurrent commits |
| A package file in `/var/run/uci` replaced the one in `/etc/config` | Abort if such a file exists |
| UCI rejected option and section names with hyphens as a parse error | The selection syntax does not allow them either |
| `ucode` sent a byte that is not valid UTF-8 unchanged | Decode strictly |
| `ucode` quoted the source line in an error message | Do not forward remote errors |
| A hard link onto an existing file or dangling symlink failed | Publication cannot replace or follow |
| `ANSIBLE_DEBUG=1` printed a `no_log` value | Do not rely on `no_log` alone |
| A local module's input was stored in plaintext in the temporary directory | Do not pass values through modules |

## Tests

`scripts/tests/test_owrt_secret_handoff.py` covers the following. Set
`OPENWRT_IMAGE` to an OpenWrt root file system image to include the tests
that read from a container over SSH. All tests use generated dummy values and search every output, log and
remaining file for them.

- No selection, no "all" option, and discovery output unchanged by the
  handoff.
- Named options, lists, special characters and anonymous sections arrive
  unchanged after decryption.
- Every row of the failure table, including signals during transfer and
  encryption.
- Unknown and changed host keys are refused.
- Existing destinations, symlinks, open directory permissions and Git work
  trees are refused. A destination created during the transfer survives.
- Invalid hosts, positional indexes, generated section names, duplicate
  selections and duplicate match values are refused.
- Staged changes, and a commit between both file reads, abort.
- The ciphertext size is the same for a short and a long value within one
  padding step.
- A failure after publication keeps the file and only causes a warning.
- Document validation covers every rule of the contract. #206 reuses these
  cases.
- No plaintext in process arguments, in files on either system, or in CI
  output.
- Hostile responses: oversized, extra items, duplicate keys, wrong types,
  invalid UTF-8, terminal control characters and template syntax.

## Decisions to confirm

1. A control-host helper instead of an Ansible playbook.
2. UCI options only in the first version.
3. An encrypted intermediate file instead of a direct import. This keeps
   #205 and #206 independent and allows an import to be repeated without
   contacting the router again.

[metadata-only]: architecture.md#secret-bearing-settings-metadata-only-discovery
