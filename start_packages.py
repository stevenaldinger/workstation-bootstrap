"""Stage 1 package install: the password manager app and command line, and Git."""

from __future__ import annotations

import re
import tempfile
import tomllib
from pathlib import Path

from start_base import MESSAGES, Context, StageError

WINGET_PREFIX = "winget:"
WINGET_LIST = ("--exact", "--accept-source-agreements", "--disable-interactivity")
VERSION_PART_RE = re.compile(r"\d+")
APPLY = ("mise", "bootstrap", "packages", "apply", "--yes")


def install_stage1(ctx: Context, stage1: Path) -> None:
    """Install the stage-1 packages unless `mise bootstrap packages status` finds none missing."""
    # Mise merges every file in its config directory with the global file, so once the clone
    # exists a re-run would see all declared packages. An empty directory keeps this stage to
    # the stage-1 list.
    with tempfile.TemporaryDirectory(prefix="stage1-") as empty:
        environment = {"MISE_GLOBAL_CONFIG_FILE": str(stage1), "MISE_CONFIG_DIR": empty}
        status = ctx.run(["mise", "bootstrap", "packages", "status", "--missing"], environment)
        if status.returncode != 0:
            pins = winget_pins(stage1)
            if pins:
                install_winget_apps(ctx, pins, environment)
            else:
                install_all(ctx, environment)
    # The installers change the machine's PATH, which this process read before they ran.
    ctx.platform.refresh_environment(ctx)


def install_all(ctx: Context, environment: dict[str, str]) -> None:
    if ctx.platform.stage1_notice:
        ctx.console.say(ctx.platform.stage1_notice)
    code = ctx.stream(list(APPLY), environment)
    if code != 0:
        raise StageError(MESSAGES["stage1.failed"].format(detail=f"exit {code}"))


def install_winget_apps(
    ctx: Context, pins: list[tuple[str, str]], environment: dict[str, str]
) -> None:
    """Install each app that is missing or older than its pin, one at a time.

    An app that updates itself, as 1Password does, runs ahead of its pin. mise counts it as
    missing, and winget refuses the older pinned version ("No applicable upgrade found") with a
    failing exit code, so an install that fails counts only when the app is still below its pin.
    """
    pending = [(pid, pin) for pid, pin in pins if not winget_satisfied(ctx, pid, pin)]
    if not pending:
        return
    if ctx.platform.stage1_notice:
        ctx.console.say(ctx.platform.stage1_notice)
    for package_id, pin in pending:
        package = f"{WINGET_PREFIX}{package_id}"
        code = ctx.stream([*APPLY, package], environment)
        if code != 0 and not winget_satisfied(ctx, package_id, pin):
            raise StageError(MESSAGES["stage1.failed"].format(detail=f"{package}: exit {code}"))


def winget_pins(stage1: Path) -> list[tuple[str, str]]:
    """(winget id, pinned version) of every winget entry in the stage-1 file, in file order."""
    document = tomllib.loads(stage1.read_text(encoding="utf-8"))
    packages = document.get("bootstrap", {}).get("packages", {})
    return [
        (key.removeprefix(WINGET_PREFIX), str(entry["version"]))
        for key, entry in packages.items()
        if key.startswith(WINGET_PREFIX) and isinstance(entry, dict) and entry.get("version")
    ]


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in VERSION_PART_RE.findall(version))


def winget_satisfied(ctx: Context, package_id: str, pin: str) -> bool:
    """Whether `winget list` shows the app at its pin or newer."""
    listed = ctx.run(["winget", "list", "--id", package_id, *WINGET_LIST], None)
    found = re.search(
        rf"(?:^|\s){re.escape(package_id)}\s+(?:[<>~]\s*)?(?P<version>\S+)",
        listed.stdout,
        re.IGNORECASE | re.MULTILINE,
    )
    if found is None:
        return False
    installed = found["version"]
    return installed == pin or version_key(installed) >= version_key(pin)
