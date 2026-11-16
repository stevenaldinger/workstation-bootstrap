"""One SSH key per machine: the machine file, the machine's name, and the key item it names."""

from __future__ import annotations

import socket
import tomllib
from pathlib import Path
from typing import Any

import pytest
from starter_support import (
    KEY_ITEM,
    LEGACY_ITEM,
    MACHINE_NAME,
    PERSONAL_ACCOUNT,
    Machine,
    build_machine,
    make_context,
    make_session,
)

import start_base as base
import start_identity as identity

HEADER = (
    "# This machine's identity for the workstation setup; written by the starter and ws, "
    "never committed."
)
LEGACY_KEY = "ssh-ed25519 AAAAlegacybody owner@old-mac"


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    built = build_machine(tmp_path, monkeypatch)
    built.sign_in(PERSONAL_ACCOUNT)
    built.integrations(on=True)
    return built


def signed_in(machine: Machine, session: Any = None) -> base.Context:
    ctx = make_context(machine, session)
    identity.sign_in(ctx)
    return ctx


def machine_file(machine: Machine) -> Path:
    return machine.home / ".config" / "ws" / "machine.toml"


def saved(machine: Machine) -> dict[str, Any]:
    return tomllib.loads(machine_file(machine).read_text(encoding="utf-8"))


def creates(machine: Machine) -> list[list[Any]]:
    return [call for call in machine.calls("op") if call[:2] == ["item", "create"]]


def titled(call: list[Any]) -> str:
    return str(call[call.index("--title") + 1])


def write_machine_file(machine: Machine, text: str) -> None:
    machine_file(machine).parent.mkdir(parents=True, exist_ok=True)
    machine_file(machine).write_text(text, encoding="utf-8")


def with_items(machine: Machine, **items: str) -> None:
    machine.update(lambda world: world["items"].update(items))


def write_public_key(ctx: base.Context, key: str) -> None:
    ctx.key_file.parent.mkdir(parents=True, exist_ok=True)
    ctx.key_file.write_text(key + "\n", encoding="utf-8")


def test_the_machine_file_lives_under_the_home_on_every_platform(machine: Machine) -> None:
    ctx = make_context(machine)
    assert ctx.machine_file == machine.home / ".config" / "ws" / "machine.toml"


def test_a_new_machine_creates_its_own_key_item_and_records_it(machine: Machine) -> None:
    ctx = signed_in(machine)
    identity.create_key(ctx)
    assert [titled(call) for call in creates(machine)] == [KEY_ITEM]
    assert saved(machine) == {"name": MACHINE_NAME, "key_item": KEY_ITEM}
    assert machine_file(machine).read_text(encoding="utf-8") == (
        f'{HEADER}\nname = "{MACHINE_NAME}"\nkey_item = "{KEY_ITEM}"\n'
    )
    assert ctx.key_file.read_text(encoding="utf-8").startswith("ssh-ed25519 AAAAC3Fake")


def test_a_second_run_uses_the_recorded_key_item_and_never_creates(machine: Machine) -> None:
    write_machine_file(machine, 'name = "studio"\nkey_item = "GitHub SSH (studio)"\n')
    with_items(machine, **{"GitHub SSH (studio)": "ssh-ed25519 AAAAstudio comment"})
    ctx = signed_in(machine)
    identity.create_key(ctx)
    identity.create_key(ctx)
    assert creates(machine) == []
    assert ctx.key_file.read_text(encoding="utf-8") == "ssh-ed25519 AAAAstudio comment\n"
    assert saved(machine) == {"name": "studio", "key_item": "GitHub SSH (studio)"}


def test_a_recorded_key_item_that_is_missing_is_created_under_that_title(
    machine: Machine,
) -> None:
    write_machine_file(machine, 'key_item = "GitHub SSH (studio)"\n')
    identity.create_key(signed_in(machine))
    assert [titled(call) for call in creates(machine)] == ["GitHub SSH (studio)"]
    assert saved(machine) == {"name": MACHINE_NAME, "key_item": "GitHub SSH (studio)"}


def test_the_configured_machine_adopts_the_legacy_item_its_key_file_matches(
    machine: Machine,
) -> None:
    with_items(machine, **{LEGACY_ITEM: LEGACY_KEY})
    session = make_session()
    ctx = signed_in(machine, session)
    write_public_key(ctx, "ssh-ed25519 AAAAlegacybody a different comment")
    identity.create_key(ctx)
    assert creates(machine) == []
    assert saved(machine) == {"name": MACHINE_NAME, "key_item": LEGACY_ITEM}
    assert ctx.key_file.read_text(encoding="utf-8") == LEGACY_KEY + "\n"
    assert "key.adopted" in session.console.shown


@pytest.mark.parametrize("local_key", [None, "ssh-ed25519 AAAAotherbody owner@new-mac"])
def test_the_legacy_item_is_not_adopted_without_a_matching_key_file(
    machine: Machine, local_key: str | None
) -> None:
    with_items(machine, **{LEGACY_ITEM: LEGACY_KEY})
    ctx = signed_in(machine)
    if local_key is not None:
        write_public_key(ctx, local_key)
    identity.create_key(ctx)
    assert [titled(call) for call in creates(machine)] == [KEY_ITEM]
    assert saved(machine)["key_item"] == KEY_ITEM
    assert machine.world["items"][LEGACY_ITEM] == LEGACY_KEY


def test_a_key_file_without_the_legacy_item_gets_a_new_item(machine: Machine) -> None:
    ctx = signed_in(machine)
    write_public_key(ctx, LEGACY_KEY)
    identity.create_key(ctx)
    assert [titled(call) for call in creates(machine)] == [KEY_ITEM]


def test_the_role_and_unknown_keys_survive_a_rewrite(machine: Machine) -> None:
    write_machine_file(
        machine, '# old comment\nzeta = "last"\nrole = "work"\nalpha = "a \\"quoted\\" value"\n'
    )
    identity.create_key(signed_in(machine))
    assert saved(machine) == {
        "name": MACHINE_NAME,
        "key_item": KEY_ITEM,
        "role": "work",
        "alpha": 'a "quoted" value',
        "zeta": "last",
    }
    lines = machine_file(machine).read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    assert [line.split(" = ")[0] for line in lines[1:]] == [
        "name",
        "key_item",
        "role",
        "alpha",
        "zeta",
    ]
    assert list(machine_file(machine).parent.glob("*.tmp")) == []


def test_values_that_need_escaping_are_written_as_valid_toml(machine: Machine) -> None:
    odd = 'tab\there "quote" back\\slash \x7f café'
    write_machine_file(machine, 'name = "studio"\n')
    identity.write_machine_file(machine_file(machine), {"name": "studio", "note key": odd})
    assert saved(machine) == {"name": "studio", "note key": odd}


@pytest.mark.parametrize(
    ("hostname", "name"),
    [
        ("Steven's MacBook Pro.local", "steven-s-macbook-pro"),
        ("TeamSnap-Mac.corp.example", "teamsnap-mac"),
        ("work/laptop_01", "work-laptop-01"),
        ("--Edge--", "edge"),
        ("", "machine"),
        ("ééé", "machine"),
    ],
)
def test_the_hostname_becomes_a_name_without_slashes(
    monkeypatch: pytest.MonkeyPatch, hostname: str, name: str
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)
    assert identity.hostname_machine_name() == name


def test_the_recorded_name_wins_over_the_hostname(machine: Machine) -> None:
    write_machine_file(machine, 'name = "studio"\n')
    identity.create_key(signed_in(machine))
    assert [titled(call) for call in creates(machine)] == ["GitHub SSH (studio)"]
    assert saved(machine) == {"name": "studio", "key_item": "GitHub SSH (studio)"}


@pytest.mark.parametrize(
    "text",
    ['name = "unterminated\n', "name = 3\n", "[table]\nkey = 'x'\n"],
)
def test_an_invalid_machine_file_stops_and_is_left_alone(machine: Machine, text: str) -> None:
    write_machine_file(machine, text)
    ctx = signed_in(machine)
    with pytest.raises(base.StageError, match="machine.toml"):
        identity.create_key(ctx)
    assert machine_file(machine).read_text(encoding="utf-8") == text
    assert creates(machine) == []


def test_a_recorded_key_item_with_a_slash_stops(machine: Machine) -> None:
    write_machine_file(machine, 'key_item = "GitHub/SSH"\n')
    with pytest.raises(base.StageError, match="slash"):
        identity.create_key(signed_in(machine))
    assert creates(machine) == []


def test_github_names_the_key_after_the_machine(machine: Machine) -> None:
    write_machine_file(machine, 'name = "studio"\n')
    ctx = signed_in(machine)
    identity.create_key(ctx)
    identity.register_key(ctx)
    adds = [call for call in machine.calls("gh") if call[:2] == ["ssh-key", "add"]]
    assert [call[call.index("--title") + 1] for call in adds] == ["workstation (studio)"]
