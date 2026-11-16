"""The SSH identity steps: sign in, integrations, key creation, and GitHub registration."""

from __future__ import annotations

import json
import os
import re
import socket
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path, PurePath

from start_base import MESSAGES, Context, Probe, StageError, run_human_step, tail

PUBLIC_KEY_FIELD_LABEL = "public key"
KEY_PREFIX = "ssh-ed25519 "
SSH_DIR_MODE = 0o700
PUBLIC_KEY_MODE = 0o644
GITHUB_HOST = "github.com"
GITHUB_SSH_TARGET = "git@github.com"
KEY_SCOPE = "admin:public_key"
# GitHub's host keys, shipped beside this file and covered by the starter's checksum manifest.
KNOWN_HOSTS = Path(__file__).with_name("github_known_hosts")
GREETING_RE = re.compile(r"Hi (?P<login>[\w-]+)! You've successfully authenticated")
MACHINE_FILE_HEADER = (
    "# This machine's identity for the workstation setup; written by the starter and ws, "
    "never committed."
)
# The machine file's keys in the order they are written; any other key follows, sorted. The
# starter writes name and key_item; the setup repository's ws writes role.
MACHINE_KEY_ORDER = ("name", "key_item", "role")
BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
NAME_UNSAFE_RE = re.compile(r"[^a-z0-9-]+")
DEFAULT_MACHINE_NAME = "machine"


def personal_account(ctx: Context) -> dict[str, str] | None:
    """The 1Password account whose email, sign-in address, shorthand, or ID is the argument."""
    completed = ctx.run(["op", "account", "list", "--format", "json"], None)
    if completed.returncode != 0:
        return None
    try:
        accounts = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    wanted = ctx.personal.strip().lower().removeprefix("https://")
    for account in accounts:
        names = {
            str(account.get(key, "")).lower().removeprefix("https://")
            for key in ("email", "url", "shorthand", "account_uuid")
        }
        if wanted in names:
            return {key: str(value) for key, value in account.items()}
    return None


def check_signed_in(ctx: Context) -> Probe:
    account = personal_account(ctx)
    if account is None:
        return Probe(False, MESSAGES["sign-in.absent"].format(account=ctx.personal))
    ctx.account_id = account["account_uuid"]
    return Probe(True)


def check_integrations(ctx: Context) -> Probe:
    vaults = ctx.run(["op", "vault", "list", "--account", ctx.account_id, "--format", "json"], None)
    if vaults.returncode != 0:
        return Probe(
            False, MESSAGES["integrations.vault-denied"].format(detail=tail(vaults.output))
        )
    return ctx.platform.agent_probe(ctx)


def open_command(ctx: Context, argv: tuple[str, ...]) -> Callable[[], None]:
    """An action that opens the app or pane; its status is ignored because the check decides."""

    def act() -> None:
        ctx.stream(list(argv), None)

    return act


def sign_in(ctx: Context) -> None:
    run_human_step(
        ctx,
        "sign-in.title",
        lambda: check_signed_in(ctx),
        open_command(ctx, ctx.platform.open_app),
        "sign-in.prompt",
        account=ctx.personal,
    )


def enable_integrations(ctx: Context) -> None:
    run_human_step(
        ctx,
        "integrations.title",
        lambda: check_integrations(ctx),
        open_command(ctx, ctx.platform.open_settings),
        ctx.platform.integrations_prompt,
    )


def item_arguments(ctx: Context) -> list[str]:
    return ["--vault", ctx.config.identity.vault, "--account", ctx.account_id]


def public_key_from_item(text: str) -> str:
    """The public key field of an `op item get --format json` document, or an empty string."""
    try:
        fields = json.loads(text).get("fields", [])
    except (json.JSONDecodeError, AttributeError):
        return ""
    for entry in fields:
        label = str(entry.get("label", "")).lower()
        if entry.get("id") == "public_key" or label == PUBLIC_KEY_FIELD_LABEL:
            return str(entry.get("value", "")).strip()
    return ""


def read_public_key(ctx: Context, title: str) -> str:
    """The key of the item `title` through `op read`, falling back to the item's JSON field."""
    identity = ctx.config.identity
    reference = f"op://{identity.vault}/{title}/{PUBLIC_KEY_FIELD_LABEL}"
    read = ctx.run(["op", "read", reference, "--account", ctx.account_id], None)
    key = read.stdout.strip()
    if read.returncode == 0 and key.startswith(KEY_PREFIX):
        return key
    item = ctx.run(["op", "item", "get", title, *item_arguments(ctx), "--format", "json"], None)
    key = public_key_from_item(item.stdout)
    if key.startswith(KEY_PREFIX):
        return key
    raise StageError(
        MESSAGES["key.unreadable"].format(item=title, detail=tail(read.output or item.output))
    )


def ensure_ssh_dir(ctx: Context) -> None:
    ctx.ssh_dir.mkdir(mode=SSH_DIR_MODE, parents=True, exist_ok=True)
    ctx.ssh_dir.chmod(SSH_DIR_MODE)


def item_titles(ctx: Context, wanted: str) -> set[str]:
    """Every item title in the vault; a failed lookup is an error, not an empty vault."""
    vault = ctx.config.identity.vault
    listing = ctx.run(["op", "item", "list", *item_arguments(ctx), "--format", "json"], None)

    def lookup_failed(detail: str) -> StageError:
        values = {"item": wanted, "vault": vault, "detail": detail}
        return StageError(MESSAGES["key.lookup-failed"].format(**values))

    if listing.returncode != 0:
        raise lookup_failed(tail(listing.output) or f"exit {listing.returncode}")
    try:
        return {str(item["title"]) for item in json.loads(listing.stdout)}
    except (ValueError, KeyError, TypeError) as error:
        raise lookup_failed(f"unreadable item list ({error})") from error


def key_item_exists(ctx: Context, title: str) -> bool:
    """Whether the vault already holds the item `title`, matched exactly."""
    return title in item_titles(ctx, title)


def read_machine_file(path: Path) -> dict[str, str]:
    """The machine file's string keys, or nothing when there is no file.

    A file that cannot be read, is not TOML, or holds anything but strings stops the run, so
    a value another tool wrote is never overwritten by a guess.
    """
    if not path.exists():
        return {}
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise StageError(MESSAGES["machine.unreadable"].format(path=path, detail=error)) from error
    for key, value in raw.items():
        if not isinstance(value, str):
            detail = f"{key} is not a string"
            raise StageError(MESSAGES["machine.unreadable"].format(path=path, detail=detail))
    return dict(raw)


def toml_string(text: str) -> str:
    """A TOML basic string: JSON's escapes, plus DEL, which TOML also forbids unescaped."""
    return json.dumps(text).replace("\x7f", "\\u007f")


def toml_key(key: str) -> str:
    return key if BARE_KEY_RE.fullmatch(key) else toml_string(key)


def write_machine_file(path: Path, values: dict[str, str]) -> None:
    """Write the machine file atomically: the known keys first, then the others sorted."""
    known = [key for key in MACHINE_KEY_ORDER if key in values]
    others = sorted(key for key in values if key not in MACHINE_KEY_ORDER)
    lines = [MACHINE_FILE_HEADER]
    lines += [f"{toml_key(key)} = {toml_string(values[key])}" for key in known + others]
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("\n".join(lines) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def hostname_machine_name() -> str:
    """The short hostname as a name: lowercase letters, digits, and dashes, never a slash."""
    short = socket.gethostname().split(".")[0].lower()
    return NAME_UNSAFE_RE.sub("-", short).strip("-") or DEFAULT_MACHINE_NAME


def machine_name(ctx: Context) -> str:
    """The name the machine file records, or the one the hostname gives."""
    return read_machine_file(ctx.machine_file).get("name") or hostname_machine_name()


def same_key(first: str, second: str) -> bool:
    """Whether two public key lines hold one key: the type and base64 body, not the comment."""
    return first.split()[:2] == second.split()[:2] and len(first.split()) > 1


def holds_legacy_key(ctx: Context, titles: set[str]) -> bool:
    """Whether this machine already uses the shared key: its public key file holds it."""
    legacy = ctx.config.identity.legacy_item_title
    if legacy not in titles or not ctx.key_file.is_file():
        return False
    local = ctx.key_file.read_text(encoding="utf-8")
    return same_key(local, read_public_key(ctx, legacy))


def resolve_key_item(ctx: Context) -> str:
    """The title of this machine's key item, recorded with its name in the machine file."""
    values = read_machine_file(ctx.machine_file)
    name = values.get("name") or hostname_machine_name()
    title = values.get("key_item", "")
    if not title:
        legacy = ctx.config.identity.legacy_item_title
        if holds_legacy_key(ctx, item_titles(ctx, legacy)):
            title = legacy
            ctx.console.say("key.adopted", item=title)
        else:
            title = ctx.config.identity.item_title(name)
    if "/" in title:
        raise StageError(MESSAGES["machine.slash"].format(item=title, path=ctx.machine_file))
    if values.get("name") != name or values.get("key_item") != title:
        write_machine_file(ctx.machine_file, {**values, "name": name, "key_item": title})
    return title


def create_key(ctx: Context) -> None:
    """Create this machine's key item and write its public half, each only when needed."""
    vault = ctx.config.identity.vault
    title = resolve_key_item(ctx)
    if not key_item_exists(ctx, title):
        generate = ["--category", "ssh", "--ssh-generate-key", "ed25519"]
        created = ctx.run(
            ["op", "item", "create", *generate, "--title", title]
            + [*item_arguments(ctx), "--format", "json"],
            None,
        )
        if created.returncode != 0:
            raise StageError(
                MESSAGES["key.unreadable"].format(item=title, detail=tail(created.output))
            )
        ctx.console.say("key.created", item=title, vault=vault)
    ensure_ssh_dir(ctx)
    content = read_public_key(ctx, title) + "\n"
    current = ctx.key_file.read_text(encoding="utf-8") if ctx.key_file.is_file() else None
    if current != content:
        ctx.key_file.write_text(content, encoding="utf-8")
    ctx.key_file.chmod(PUBLIC_KEY_MODE)


def ssh_option(name: str, value: object) -> str:
    """An `-o` value whose argument may hold spaces, quoted the way ssh_config(5) allows.

    A path is written with forward slashes, which every ssh accepts and which a backslash
    escape in the option value cannot misread.
    """
    text = value.as_posix() if isinstance(value, PurePath) else str(value)
    if '"' in text:
        raise StageError(f"cannot pass a path containing a double quote to ssh: {text}")
    return f'{name}="{text}"'


def ssh_options(ctx: Context) -> list[str]:
    """ssh options for the 1Password agent, the workstation key, and GitHub's pinned host keys."""
    platform = ctx.platform
    options = [
        # Windows OpenSSH reaches the 1Password agent through its default pipe.
        *([ssh_option("IdentityAgent", ctx.agent_socket)] if platform.agent_option else []),
        "IdentitiesOnly=yes",
        "StrictHostKeyChecking=yes",
        ssh_option("UserKnownHostsFile", KNOWN_HOSTS),
        f"GlobalKnownHostsFile={platform.null_device}",
        # A pinned file must not be rewritten when the server offers its other keys.
        "UpdateHostKeys=no",
    ]
    return ["-F", platform.null_device, *(arg for option in options for arg in ("-o", option))] + [
        "-i",
        ctx.key_file.as_posix(),
    ]


def handshake(ctx: Context) -> Probe:
    """Whether GitHub authenticates the workstation key through the agent."""
    ssh = ctx.platform.tool_path("ssh")
    command = [ssh, "-T", *ssh_options(ctx), "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    result = ctx.run([*command, GITHUB_SSH_TARGET], None)
    if GREETING_RE.search(result.output):
        return Probe(True)
    return Probe(False, tail(result.output) or "no output from ssh")


def token_scopes(ctx: Context) -> tuple[bool, bool]:
    """(signed in to GitHub, token holds the key-registration scope)."""
    status = ctx.run(["gh", "auth", "status", "--hostname", GITHUB_HOST], None)
    return status.returncode == 0, KEY_SCOPE in status.output


def check_scope(ctx: Context) -> Probe:
    _, has_scope = token_scopes(ctx)
    if has_scope:
        return Probe(True)
    return Probe(False, MESSAGES["approval.scope-missing"].format(scope=KEY_SCOPE))


def approve_github(ctx: Context) -> None:
    signed_in, _ = token_scopes(ctx)
    if signed_in:
        command = ["gh", "auth", "refresh", "--hostname", GITHUB_HOST, "--scopes", KEY_SCOPE]
    else:
        login = ["--hostname", GITHUB_HOST, "--git-protocol", "ssh", "--web", "--skip-ssh-key"]
        command = ["gh", "auth", "login", *login, "--scopes", KEY_SCOPE]
    ctx.stream(command, None)


def key_is_registered(ctx: Context, key: str) -> bool:
    """Whether GitHub already lists the key (matched by its base64 body)."""
    listing = ctx.run(["gh", "ssh-key", "list"], None)
    parts = key.split()
    return listing.returncode == 0 and len(parts) > 1 and parts[1] in listing.output


def drop_scope(ctx: Context) -> None:
    """Remove the key-registration scope from the token when it still holds it.

    The scope is broader than the starter needs, so a token that keeps it stops the run. The
    check runs on every pass, which lets a repeated run finish a drop that failed earlier.
    """
    _, has_scope = token_scopes(ctx)
    if not has_scope:
        return
    dropped = ctx.stream(
        ["gh", "auth", "refresh", "--hostname", GITHUB_HOST, "--remove-scopes", KEY_SCOPE], None
    )
    if dropped != 0:
        raise StageError(
            MESSAGES["register.scope-kept"].format(scope=KEY_SCOPE, detail=f"exit {dropped}")
        )


def register_key(ctx: Context) -> None:
    """Make GitHub accept the key: sign in, add it, drop the extra scope, and verify."""
    if handshake(ctx).ok:
        drop_scope(ctx)
        return
    run_human_step(
        ctx,
        "register.title",
        lambda: check_scope(ctx),
        lambda: approve_github(ctx),
        "approval.prompt",
        waits=False,
    )
    key = ctx.key_file.read_text(encoding="utf-8").strip()
    if not key_is_registered(ctx, key):
        title = f"workstation ({machine_name(ctx)})"
        added = ctx.run(
            [
                "gh",
                "ssh-key",
                "add",
                str(ctx.key_file),
                "--type",
                "authentication",
                "--title",
                title,
            ],
            None,
        )
        if added.returncode != 0:
            raise StageError(MESSAGES["register.failed"].format(detail=tail(added.output)))
        ctx.console.say("register.registered")
    drop_scope(ctx)
    verdict = handshake(ctx)
    if not verdict.ok:
        raise StageError(MESSAGES["register.handshake-failed"].format(detail=verdict.detail))
