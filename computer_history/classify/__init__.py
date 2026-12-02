"""The classifier's one seam to the model, and the OpenRouter API key it needs.

    api_key.py   the profile's Keychain entry (dev and stable apart) for the
                 OpenRouter API key, read, stored and checked for (without
                 reading it) through the host adapter; with no key,
                 classification is off
        |
    client.py    ModelClient (the Protocol): a request (messages, a strict JSON
                 schema, an output-token cap) -> the reply's text with the tokens
                 and cost OpenRouter reported (also carried by a failed call that
                 reported them), ModelTimeout and ModelRateLimited among its
                 failures; OpenRouterClient sends it over HTTPS with the model, the
                 routing every call carries and a 120 s deadline on the whole call

Commands build an OpenRouterClient from the key and pass it down; tests pass the
scripted fake model kept beside the fake host adapter.
"""

from computer_history.classify.api_key import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    ApiKeyNotStored,
    api_key_set,
    read_api_key,
    store_api_key,
)
from computer_history.classify.client import (
    CALL_TIMEOUT_SECONDS,
    MODEL,
    OPENROUTER_URL,
    PROVIDER_ROUTING,
    HttpAnswer,
    Message,
    ModelCallFailed,
    ModelClient,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
    OpenRouterClient,
    Role,
    Usage,
    post_json,
)

__all__ = [
    "API_KEY_ACCOUNT",
    "API_KEY_SERVICES",
    "CALL_TIMEOUT_SECONDS",
    "MODEL",
    "OPENROUTER_URL",
    "PROVIDER_ROUTING",
    "ApiKeyNotStored",
    "HttpAnswer",
    "Message",
    "ModelCallFailed",
    "ModelClient",
    "ModelRateLimited",
    "ModelReply",
    "ModelRequest",
    "ModelTimeout",
    "OpenRouterClient",
    "Role",
    "Usage",
    "api_key_set",
    "post_json",
    "read_api_key",
    "store_api_key",
]
