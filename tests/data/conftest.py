import pytest
from fake_model import NoLiveModel

from computer_history.cli import dev as cli_dev


@pytest.fixture(autouse=True)
def no_live_recording_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_dev, "OpenRouterClient", NoLiveModel)
