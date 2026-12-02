"""The scrubber: secrets become typed markers, and developer text that only looks random passes.

Every secret is generated here at run time from a seeded Random, so none is committed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import string
import tomllib
import uuid
from collections.abc import Callable
from importlib import resources

import pytest

from computer_history.scrub import scrub_secrets
from computer_history.scrub.gitleaks import CONFIG_NAME, go_to_python, rule_set
from computer_history.scrub.markers import Priority, Span, replace_spans

ALNUM = string.ascii_letters + string.digits
URL_SAFE = ALNUM + "_-"
SECRET_SEED = 279
SURVIVING_RUN = 10

Generator = Callable[[random.Random], str]


def chars(r: random.Random, n: int, alphabet: str = ALNUM) -> str:
    return "".join(r.choice(alphabet) for _ in range(n))


def hex_chars(r: random.Random, n: int) -> str:
    return chars(r, n, "0123456789abcdef")


def jwt(r: random.Random) -> str:
    def part(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode().rstrip("=")

    claims = {"sub": hex_chars(r, 8), "name": "Test User", "iat": 1700000000}
    header = part(b'{"alg":"HS256","typ":"JWT"}')
    return f"{header}.{part(json.dumps(claims).encode())}.{part(r.randbytes(32))}"


PREFIXED: dict[str, tuple[Generator, str]] = {
    "aws-access-key": (
        lambda r: "AKIA" + chars(r, 16, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"),
        "AWS_ACCESS_KEY_ID",
    ),
    "github-classic": (lambda r: "ghp_" + chars(r, 36), "GITHUB_TOKEN"),
    "github-fine-grained": (lambda r: f"github_pat_{chars(r, 22)}_{chars(r, 59)}", "GH_TOKEN"),
    "github-oauth": (lambda r: "gho_" + chars(r, 36), "GITHUB_OAUTH"),
    "anthropic": (lambda r: "sk-ant-api03-" + chars(r, 93, URL_SAFE) + "AA", "ANTHROPIC_API_KEY"),
    "slack-bot": (
        lambda r: f"xoxb-{r.randint(10**11, 10**12)}-{r.randint(10**11, 10**12)}-{chars(r, 24)}",
        "SLACK_BOT_TOKEN",
    ),
    "stripe": (lambda r: "sk_live_" + chars(r, 24), "STRIPE_SECRET_KEY"),
    "google-api": (lambda r: "AIza" + chars(r, 35, URL_SAFE), "GOOGLE_API_KEY"),
    "jwt": (jwt, "ACCESS_TOKEN"),
    "sendgrid": (
        lambda r: f"SG.{chars(r, 22, URL_SAFE)}.{chars(r, 43, URL_SAFE)}",
        "SENDGRID_API_KEY",
    ),
    "npm": (lambda r: "npm_" + chars(r, 36), "NPM_TOKEN"),
    "gitlab": (lambda r: "glpat-" + chars(r, 20, URL_SAFE), "GITLAB_TOKEN"),
    "digitalocean": (lambda r: "dop_v1_" + hex_chars(r, 64), "DIGITALOCEAN_TOKEN"),
    "linear": (lambda r: "lin_api_" + chars(r, 40), "LINEAR_API_KEY"),
}
NAMED_ONLY: dict[str, tuple[Generator, str]] = {
    "aws-secret-key": (lambda r: chars(r, 40, ALNUM + "/+"), "AWS_SECRET_ACCESS_KEY"),
    "hex-secret": (lambda r: hex_chars(r, 40), "CLIENT_SECRET"),
}
CONTEXTS: dict[str, Callable[[str, str], str]] = {
    "bare": lambda name, value: f"I pasted the value {value} into the chat by mistake",
    "assign": lambda name, value: f"export {name}={value}",
    "json": lambda name, value: json.dumps({name.lower(): value, "region": "us-east-1"}),
    "shell": lambda name, value: (
        f'curl -H "Authorization: Bearer {value}" https://api.example.com/me'
    ),
}
NAMED_CONTEXTS = ("assign", "json", "shell")


def secret(kind: str, generator: Generator) -> str:
    return generator(random.Random(f"{SECRET_SEED}:{kind}"))


def assert_scrubbed(text: str, value: str) -> str:
    out = scrub_secrets(text)
    runs = {value[i : i + SURVIVING_RUN] for i in range(len(value) - SURVIVING_RUN + 1)}
    survived = sorted(run for run in runs if run in out)
    assert not survived, f"part of the secret survived scrubbing: {out!r}"
    assert "[secret:" in out
    return out


CASES = [(kind, context) for kind in PREFIXED for context in CONTEXTS] + [
    (kind, context) for kind in NAMED_ONLY for context in NAMED_CONTEXTS
]


@pytest.mark.parametrize(("kind", "context"), CASES, ids=[f"{k}-{c}" for k, c in CASES])
def test_a_secret_in_any_context_becomes_a_typed_marker(kind: str, context: str) -> None:
    generator, name = {**PREFIXED, **NAMED_ONLY}[kind]
    value = secret(kind, generator)

    assert_scrubbed(CONTEXTS[context](name, value), value)


def test_the_marker_names_the_rule_that_found_the_secret() -> None:
    token = secret("github-classic", PREFIXED["github-classic"][0])
    key = secret("aws-access-key", PREFIXED["aws-access-key"][0])

    assert (
        scrub_secrets(f"export GITHUB_TOKEN={token}") == "export GITHUB_TOKEN=[secret:github-pat]"
    )
    assert scrub_secrets(f"key {key} leaked") == "key [secret:aws-access-token] leaked"


def test_the_text_around_a_secret_is_kept_byte_for_byte() -> None:
    token = secret("github-classic", PREFIXED["github-classic"][0])
    before, after = "Fix login — naïve ✓ before ", " and after\twith tabs"

    assert scrub_secrets(f"{before}{token}{after}") == f"{before}[secret:github-pat]{after}"


@pytest.mark.parametrize("scheme", ["https", "postgres", "redis"])
def test_a_password_in_a_urls_user_info_becomes_a_marker(scheme: str) -> None:
    password = secret(f"url-{scheme}", lambda r: chars(r, 20))

    out = assert_scrubbed(f"git clone {scheme}://octocat:{password}@example.com/org/repo", password)

    assert out == f"git clone {scheme}://[secret:url-credential]@example.com/org/repo"


@pytest.mark.parametrize(
    "parameter",
    ["token", "access_token", "api_key", "key", "sig", "X-Amz-Signature", "client_secret"],
)
def test_a_secret_named_query_parameter_becomes_a_marker(parameter: str) -> None:
    value = secret(f"query-{parameter}", lambda r: chars(r, 32))

    out = assert_scrubbed(
        f"https://app.example.com/cb?state=ok&{parameter}={value}&next=/home", value
    )

    assert out.endswith(f"&{parameter}=[secret:url-query-secret]&next=/home")


def generic_key() -> str:
    return secret("generic-key", lambda r: chars(r, 24))


@pytest.mark.parametrize(
    "before",
    ['import { a } from "b" config', 'SRCREV = "abc" config', "--mount=type=secret,id=x config"],
    ids=["js-import", "yocto-src", "docker-mount"],
)
def test_a_line_allowlist_elsewhere_in_collapsed_text_exempts_no_key(before: str) -> None:
    key = generic_key()

    assert scrub_secrets(f'{before} api_key = "{key}"') == (
        f'{before} api_key = "[secret:generic-api-key]"'
    )


def test_a_token_in_a_url_fragment_becomes_a_marker() -> None:
    token = secret("fragment", lambda r: "ya29." + chars(r, 40))

    out = assert_scrubbed(
        f"https://app.example.com/cb#access_token={token}&token_type=Bearer", token
    )

    assert (
        out == "https://app.example.com/cb#access_token=[secret:url-query-secret]&token_type=Bearer"
    )


def test_a_secret_right_after_non_ascii_letters_becomes_a_marker() -> None:
    key = secret("aws-access-key", PREFIXED["aws-access-key"][0])

    assert scrub_secrets(f"\u65e5\u672c{key} x") == "\u65e5\u672c[secret:aws-access-token] x"


def test_partly_overlapping_spans_become_one_marker_labelled_by_the_longer() -> None:
    text = "".join(string.ascii_letters[:50])
    spans = [Span(10, 20, "a", Priority.NAMED), Span(15, 40, "b", Priority.NAMED)]

    assert replace_spans(text, spans) == f"{text[:10]}[secret:b]{text[40:]}"


def test_a_named_rule_labels_a_secret_a_generic_span_starts_before() -> None:
    text = "x" * 30
    spans = [
        Span(4, 25, "generic-api-key", Priority.GENERIC),
        Span(5, 25, "github-pat", Priority.NAMED),
    ]

    assert replace_spans(text, spans) == "xxxx[secret:github-pat]xxxxx"


def test_a_private_key_block_is_scrubbed_whole() -> None:
    r = random.Random(SECRET_SEED)
    body = [base64.b64encode(r.randbytes(48)).decode() for _ in range(12)]
    pem = " ".join(["-----BEGIN RSA PRIVATE KEY-----", *body, "-----END RSA PRIVATE KEY-----"])

    out = scrub_secrets(f"cat id_rsa {pem} $")

    assert not any(line in out for line in body), out


def developer_text() -> dict[str, str]:
    r = random.Random(SECRET_SEED)

    def b64(size: int) -> str:
        return base64.b64encode(r.randbytes(size)).decode()

    def ident(size: int) -> str:
        return chars(r, size, string.ascii_letters)

    def sha256() -> str:
        return hashlib.sha256(r.randbytes(8)).hexdigest()

    def minified() -> str:
        call = f"return e.{ident(14)}(t)||this.{ident(22)}[t]"
        return f"function {ident(2)}(e,t){{{call}}}var {ident(30)}=window.{ident(26)}||{{}};"

    def chunk() -> str:
        name = f"{hex_chars(r, 8)}-{hex_chars(r, 16)}.js?v={hex_chars(r, 10)}"
        return f'<div class="css-{chars(r, 6)}"> https://cdn.example.com/_next/static/{name}'

    sha = [hashlib.sha1(r.randbytes(8)).hexdigest() for _ in range(20)]
    wheel = "https://files.pythonhosted.org/x.whl"
    return {
        "git log": " ".join(f"commit {s} Merge pull request #{n}" for n, s in enumerate(sha)),
        "short shas": " ".join(f"{s[:7]} Fix the thing" for s in sha),
        "uuids": " ".join(
            f'{{"session_id": "{uuid.UUID(int=r.getrandbits(128), version=4)}", "ts": {n}}}'
            for n in range(20)
        ),
        "npm lock": " ".join(f'"integrity": "sha512-{b64(64)}",' for _ in range(10)),
        "uv lock": " ".join(
            f'{{ url = "{wheel}", hash = "sha256:{sha256()}" }}' for _ in range(10)
        ),
        "digests": " ".join(
            f"Digest: sha256:{sha256()} md5: {hashlib.md5(r.randbytes(8)).hexdigest()}"
            for _ in range(10)
        ),
        "base64": " ".join(
            [f"data:image/png;base64,{b64(300)}", *(f'const blob = "{b64(90)}";' for _ in range(5))]
        ),
        "minified": " ".join(minified() for _ in range(10)),
        "hashed assets": " ".join(chunk() for _ in range(10)),
        "look-alikes": (
            "token_count = len(tokens) api_key = os.environ['API_KEY'] password = getpass()"
            ' SECRET_KEY = "changeme" ${{ secrets.GITHUB_TOKEN }} token=None'
        ),
        "plain urls": (
            "https://www.google.com/search?q=sqlite+upsert&oq=sqlite&sourceid=chrome&ie=UTF-8"
            " https://github.com/thewisepup/open-computer-history/pull/279?tab=files"
            " ssh://git@github.com/x/y.git http://localhost:8080/api/0 http://127.0.0.1:5600/"
            " https://example.com/page?utm_source=newsletter&utm_campaign=december_launch_2026"
        ),
    }


@pytest.mark.parametrize("kind", list(developer_text()))
def test_developer_text_that_only_looks_random_is_not_flagged(kind: str) -> None:
    text = developer_text()[kind]

    assert scrub_secrets(text) == text


def test_scrubbing_scrubbed_text_changes_nothing() -> None:
    once = [
        scrub_secrets(CONTEXTS[context](name, secret(kind, generator)))
        for kind, (generator, name) in PREFIXED.items()
        for context in CONTEXTS
    ]

    assert [scrub_secrets(text) for text in once] == once


def test_every_rule_in_the_vendored_config_loads_except_the_file_name_ones() -> None:
    config = tomllib.loads(
        resources.files("computer_history.scrub").joinpath(CONFIG_NAME).read_text("utf-8")
    )
    regex_rules = {rule["id"] for rule in config["rules"] if "regex" in rule}
    path_rules = {rule["id"] for rule in config["rules"] if "regex" in rule and "path" in rule}
    loaded = rule_set()

    assert {rule.id for rule in loaded.rules} == regex_rules - path_rules


@pytest.mark.parametrize(
    ("go", "python"),
    [
        (r"(?i)\b(abc|def)\z", r"(?i)\b(abc|def)\Z"),
        (r"x(?i)ab|cd", r"x(?i:ab)|(?i:cd)"),
        (r"(a(?i)b|c)d", r"(a(?i:b)|(?i:c))d"),
        (r"[[:alnum:]_]{8}", r"[a-zA-Z0-9_]{8}"),
        (r"(?<key>\w+)", r"(?P<key>\w+)"),
        (r"[(|)]\(", r"[(|)]\("),
    ],
)
def test_go_syntax_is_translated_to_pythons(go: str, python: str) -> None:
    assert go_to_python(go) == python
