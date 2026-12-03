from __future__ import annotations

import argparse
from collections.abc import Callable

from computer_history.classify import store_api_key
from computer_history.cli.key_prompt import hidden_key

KEY_PROMPT = "OpenRouter API key (typing is hidden): "


def add_classifier_commands(classifier: argparse.ArgumentParser) -> None:
    commands = classifier.add_subparsers(dest="classifier_command", required=True)
    help_text = (
        "Prompt for the OpenRouter API key without echoing it and store it in this profile's"
        " Keychain entry (dev and stable have their own), replacing any key stored before."
    )
    commands.add_parser("set-key", help=help_text, description=help_text)


def cmd_classifier(args: argparse.Namespace) -> int:
    return CLASSIFIER_HANDLERS[args.classifier_command](args)


def cmd_set_key(args: argparse.Namespace) -> int:
    service = store_api_key(args.host, args.profile, hidden_key(KEY_PROMPT))
    print(f'Stored the OpenRouter API key in the Keychain entry "{service}".')
    return 0


CLASSIFIER_HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {"set-key": cmd_set_key}
