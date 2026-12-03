from __future__ import annotations

from computer_history.classify import API_KEY_ACCOUNT, store_openrouter_key
from computer_history.failures import CommandFailed
from computer_history.host import Host
from computer_history.store import DEV_FOLDER_NAME

EVAL_API_KEY_SERVICE = f"{DEV_FOLDER_NAME} eval OpenRouter API key"
NO_EVAL_API_KEY = "no eval API key, run `dev eval set-key`"


class EvalKeyMissing(CommandFailed):
    """The eval's own OpenRouter API key is not in the Keychain."""


def require_eval_api_key(host: Host) -> str:
    """The eval's own OpenRouter API key, kept apart from the classifier's."""
    key = host.keychain_password(EVAL_API_KEY_SERVICE, API_KEY_ACCOUNT)
    if key is None:
        raise EvalKeyMissing(NO_EVAL_API_KEY)
    return key


def store_eval_api_key(host: Host, key: str) -> str:
    """Store the eval's own OpenRouter API key, replacing any stored before, and return its
    Keychain entry's service name."""
    return store_openrouter_key(host, EVAL_API_KEY_SERVICE, key)
