from __future__ import annotations

import inspect

from fake_host import FakeHost, FakeHostOptions


def test_fake_host_options_name_every_fake_host_keyword() -> None:
    keywords = set(inspect.signature(FakeHost.__init__).parameters) - {"self"}
    assert set(FakeHostOptions.__annotations__) == keywords
