"""A stage-1 winget app at its pin or newer is installed, so a re-run leaves it alone.

mise counts a winget package whose installed version differs from the pin as missing, and
winget answers a pinned install over a newer version with "No applicable upgrade found" and a
failing exit code. 1Password updates itself, so a re-run of the starter stopped at stage 1.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from starter_support import Machine, build_machine, make_context, make_session

import start_base as base
import start_packages

STAGE1 = """\
[bootstrap.packages]
"winget:AgileBits.1Password"     = { version = "8.12.44.33", os = ["windows"] }  # purpose: app
"winget:Git.Git"                 = { version = "2.56.0.4", os = ["windows"] }    # purpose: git
"""

NO_UPGRADE = "Found an existing package already installed.\nNo applicable upgrade found.\n"


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    return build_machine(tmp_path, monkeypatch)


class Host:
    """`mise` and `winget` answers for stage 1, with every command recorded."""

    def __init__(self, installed: dict[str, str]) -> None:
        self.installed = dict(installed)
        self.applied: list[str] = []
        self.apply_code = 0
        self.installs: dict[str, str] = {}

    def run(
        self, argv: Sequence[str], env: Mapping[str, str] | None = None, *, timeout: float = 0
    ) -> base.Completed:
        command = list(argv)
        if command[:4] == ["mise", "bootstrap", "packages", "status"]:
            return base.Completed(1, "", "")
        if command[1:2] == ["list"]:
            package = command[command.index("--id") + 1]
            version = self.installed.get(package)
            listing = f"Name Id Version\n---\nApp {package} {version} winget\n" if version else ""
            return base.Completed(0 if version else 1, listing, "")
        return base.Completed(0, "", "")

    def stream(self, argv: Sequence[str], _env: Mapping[str, str] | None) -> int:
        package = list(argv)[-1]
        self.applied.append(package)
        package_id = package.removeprefix("winget:")
        if package_id in self.installs:
            self.installed[package_id] = self.installs[package_id]
            return 0
        return self.apply_code


def context(machine: Machine, tmp_path: Path, host: Host) -> tuple[base.Context, Path]:
    ctx = make_context(machine, make_session())
    ctx.run = host.run
    ctx.stream = host.stream
    stage1 = tmp_path / "stage1-windows.toml"
    stage1.write_text(STAGE1, encoding="utf-8")
    return ctx, stage1


def test_apps_at_or_past_their_pins_install_nothing(machine: Machine, tmp_path: Path) -> None:
    host = Host({"AgileBits.1Password": "8.12.50.1", "Git.Git": "2.56.0.4"})
    ctx, stage1 = context(machine, tmp_path, host)
    start_packages.install_stage1(ctx, stage1)
    assert host.applied == []


def test_an_app_ahead_of_its_pin_does_not_stop_the_install_of_another(
    machine: Machine, tmp_path: Path
) -> None:
    host = Host({"AgileBits.1Password": "8.12.50.1"})
    host.installs["Git.Git"] = "2.56.0.4"
    host.apply_code = 1
    ctx, stage1 = context(machine, tmp_path, host)
    start_packages.install_stage1(ctx, stage1)
    assert host.applied == ["winget:Git.Git"]


def test_an_app_that_stays_older_than_its_pin_still_fails(machine: Machine, tmp_path: Path) -> None:
    host = Host({"AgileBits.1Password": "8.12.44.33", "Git.Git": "2.40.0"})
    host.apply_code = 1
    ctx, stage1 = context(machine, tmp_path, host)
    with pytest.raises(base.StageError, match="Git.Git"):
        start_packages.install_stage1(ctx, stage1)
    assert host.applied == ["winget:Git.Git"]


def test_a_failed_install_that_left_the_app_at_its_pin_counts_as_done(
    machine: Machine, tmp_path: Path
) -> None:
    host = Host({"AgileBits.1Password": "8.12.44.33"})
    host.installs["Git.Git"] = "2.56.0.4"
    ctx, stage1 = context(machine, tmp_path, host)
    real_stream = host.stream

    def failing_stream(argv: Sequence[str], env: Mapping[str, str] | None) -> int:
        real_stream(argv, env)
        return 1

    ctx.stream = failing_stream
    start_packages.install_stage1(ctx, stage1)
    assert host.applied == ["winget:Git.Git"]
