from __future__ import annotations

import getpass
import json
from pathlib import Path

import pytest
from cli_output import STATUS, RunCli, section
from fake_host import FakeHost

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    ApiKeyNotStored,
    api_key_set,
    read_api_key,
    store_api_key,
)
from computer_history.cli import app as cli_app
from computer_history.cli.classifier import KEY_PROMPT
from computer_history.host import HostError
from computer_history.store import Profile

KEY = "sk-or-v1-" + "fedcba9876543210" * 4
DEV_ENTRY = (API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT)
NO_KEY_LINE = "  off: no API key, run `classifier set-key`"


def typed(
    monkeypatch: pytest.MonkeyPatch, answer: str | type[KeyboardInterrupt] | None
) -> list[str]:
    prompts: list[str] = []

    def hidden_prompt(prompt: str = "") -> str:
        prompts.append(prompt)
        if answer is None:
            raise EOFError
        if not isinstance(answer, str):
            raise answer
        return answer

    monkeypatch.setattr(getpass, "getpass", hidden_prompt)
    return prompts


def test_set_key_prompts_without_echo_and_stores_the_key_in_the_dev_entry(
    monkeypatch: pytest.MonkeyPatch, run: RunCli, log_dir: Path
) -> None:
    prompts = typed(monkeypatch, f"  {KEY}\n")
    host = FakeHost()

    code, out, err = run(cli_app.CODE_LOCATION, "classifier", "set-key", host=host)

    assert code == 0, err
    assert prompts == [KEY_PROMPT]
    assert host.keychain == {DEV_ENTRY: KEY}
    assert out[1:] == [f'Stored the OpenRouter API key in the Keychain entry "{DEV_ENTRY[0]}".']
    logged = "".join(path.read_text() for path in log_dir.iterdir())
    assert "api key stored" in logged
    assert KEY not in logged + "\n".join(out) + err + repr(host.calls)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("   ", "no key given, nothing stored"),
        (None, "no key given, nothing stored"),
        ("sk-or-v1-abc def", "the key holds spaces or unprintable characters"),
        (KeyboardInterrupt, "interrupted, nothing stored"),
    ],
    ids=["blank", "ctrl-d", "inner-space", "ctrl-c"],
)
def test_set_key_refuses_a_blank_or_garbled_key_and_stores_nothing(
    monkeypatch: pytest.MonkeyPatch,
    run: RunCli,
    answer: str | type[KeyboardInterrupt] | None,
    reason: str,
) -> None:
    typed(monkeypatch, answer)
    host = FakeHost()

    code, _, err = run(cli_app.CODE_LOCATION, "classifier", "set-key", host=host)

    assert code == 1
    assert f"classifier set-key failed: {reason}" in err
    assert host.keychain == {}
    assert not isinstance(answer, str) or answer not in err
    assert "Traceback" not in err


def test_set_key_reports_a_keychain_that_refuses_the_write(
    monkeypatch: pytest.MonkeyPatch, run: RunCli
) -> None:
    typed(monkeypatch, KEY)
    host = FakeHost(
        keychain_error="could not write the Keychain entry: User interaction is not allowed."
    )

    code, _, err = run(cli_app.CODE_LOCATION, "classifier", "set-key", host=host)

    assert code == 1
    assert err == (
        "classifier set-key failed: could not write the Keychain entry: User interaction is not"
        " allowed.\n"
    )


def test_dev_and_stable_keep_their_keys_in_separate_entries() -> None:
    host = FakeHost()

    store_api_key(host, Profile.STABLE, "sk-or-v1-stable")
    store_api_key(host, Profile.DEV, "sk-or-v1-dev")

    assert API_KEY_SERVICES[Profile.STABLE] != API_KEY_SERVICES[Profile.DEV]
    assert read_api_key(host, Profile.STABLE) == "sk-or-v1-stable"
    assert read_api_key(host, Profile.DEV) == "sk-or-v1-dev"
    with pytest.raises(ApiKeyNotStored):
        store_api_key(host, Profile.DEV, "")


def status_lines(run: RunCli, db_path: Path, host: FakeHost, *argv: str) -> list[str]:
    code, out, err = run(
        cli_app.CODE_LOCATION, *STATUS, "--db-path", str(db_path), *argv, host=host
    )
    assert code == 0, err
    return out


@pytest.mark.parametrize(
    ("host", "line"),
    [
        (FakeHost(), NO_KEY_LINE),
        (
            FakeHost(keychain={DEV_ENTRY: KEY}),
            f'  api key       set (Keychain entry "{DEV_ENTRY[0]}")',
        ),
        (
            FakeHost(keychain_error="could not read the Keychain entry: locked"),
            "  api key       cannot be read: could not read the Keychain entry: locked",
        ),
    ],
    ids=["no-key", "key-set", "keychain-error"],
)
def test_status_says_whether_classification_has_its_api_key(
    run: RunCli, db_path: Path, host: FakeHost, line: str
) -> None:
    out = status_lines(run, db_path, host)

    assert section(out, "Classification:") == [line]
    assert KEY not in "\n".join(out)


def test_status_json_says_no_api_key_is_set(run: RunCli, db_path: Path) -> None:
    code, out, err = run(
        cli_app.CODE_LOCATION, *STATUS, "--db-path", str(db_path), "--json", host=FakeHost()
    )

    assert code == 0, err
    assert json.loads("\n".join(out))["classification"] == {
        "keychain_service": DEV_ENTRY[0],
        "api_key": "unset",
        "cap": {"daily_usd": 2.0, "monthly_usd": 20.0},
        "spend": None,
        "capped": None,
        "api_key_error": None,
        "config_problems": [],
        "work_types": None,
        "nudge": None,
        "frontier": None,
        "streak": None,
        "streak_error": None,
        "needs_you": None,
    }


def test_an_entry_holding_an_empty_key_is_set_for_status_and_for_the_client() -> None:
    host = FakeHost(keychain={DEV_ENTRY: ""})

    assert api_key_set(host, Profile.DEV)
    assert read_api_key(host, Profile.DEV) == ""


@pytest.mark.parametrize("service", ['Svc" -a evil', "Svc\\", "Svc\nx", ""])
def test_the_fake_host_refuses_the_keychain_names_the_live_one_does(service: str) -> None:
    host = FakeHost()

    with pytest.raises(HostError, match="quote, backslash or control character"):
        host.set_keychain_password(service, API_KEY_ACCOUNT, KEY)

    assert host.keychain == {}
