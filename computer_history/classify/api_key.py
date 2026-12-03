from __future__ import annotations

import logging

from computer_history.failures import CommandFailed
from computer_history.host import Host, HostError
from computer_history.logs import fields
from computer_history.store import DEV_FOLDER_NAME, LIVE_FOLDER_NAME, Profile

API_KEY_ACCOUNT = "openrouter"
API_KEY_SERVICES = {
    Profile.STABLE: f"{LIVE_FOLDER_NAME} OpenRouter API key",
    Profile.DEV: f"{DEV_FOLDER_NAME} OpenRouter API key",
}

NO_API_KEY = "no API key, run `classifier set-key`"

log = logging.getLogger(__name__)


class ApiKeyNotStored(CommandFailed):
    """The OpenRouter API key was refused or could not be written to the Keychain."""


class ClassifierOff(CommandFailed):
    """The profile has no OpenRouter API key, so classification is off."""


def require_api_key(host: Host, profile: Profile) -> str:
    """The profile's OpenRouter API key, raising ClassifierOff when none is stored."""
    key = read_api_key(host, profile)
    if key is None:
        raise ClassifierOff(NO_API_KEY)
    return key


def read_api_key(host: Host, profile: Profile) -> str | None:
    """The profile's OpenRouter API key from the Keychain, or None when its entry is missing."""
    return host.keychain_password(API_KEY_SERVICES[profile], API_KEY_ACCOUNT)


def api_key_set(host: Host, profile: Profile) -> bool:
    """Whether the profile's Keychain entry holds an OpenRouter API key, checked without reading
    the key."""
    return host.has_keychain_password(API_KEY_SERVICES[profile], API_KEY_ACCOUNT)


def store_api_key(host: Host, profile: Profile, key: str) -> str:
    """Store the key in the profile's Keychain entry, replacing any stored before, and return the
    entry's service name."""
    return store_openrouter_key(host, API_KEY_SERVICES[profile], key)


def store_openrouter_key(host: Host, service: str, key: str) -> str:
    """Store an OpenRouter API key in the Keychain entry the service names, replacing any stored
    before, and return the service name."""
    key = key.strip()
    if not key:
        raise ApiKeyNotStored("no key given, nothing stored")
    if any(char.isspace() or not char.isprintable() for char in key):
        raise ApiKeyNotStored(
            "the key holds spaces or unprintable characters, which an OpenRouter key never does;"
            " nothing stored"
        )
    try:
        host.set_keychain_password(service, API_KEY_ACCOUNT, key)
    except HostError as exc:
        raise ApiKeyNotStored(str(exc)) from None
    log.info("api key stored", extra=fields(keychain_service=service))
    return service
