from __future__ import annotations

import getpass
import sys

from computer_history.classify import ApiKeyNotStored


def hidden_key(prompt: str) -> str:
    """The key typed at a prompt that doesn't echo it, empty for Ctrl-D."""
    try:
        return getpass.getpass(prompt)
    except EOFError:
        return ""
    except KeyboardInterrupt:
        print(file=sys.stderr)
        raise ApiKeyNotStored("interrupted, nothing stored") from None
