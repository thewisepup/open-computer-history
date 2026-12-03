from __future__ import annotations

import pytest
from fake_model import NoLiveModel
from shared_datasets import SharedDatasetLoader, shared_dataset_loader, shared_root

from computer_history.cli import dev as cli_dev


@pytest.fixture(autouse=True)
def no_live_recording_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_dev, "OpenRouterClient", NoLiveModel)


@pytest.fixture(scope="session")
def shared_dataset(tmp_path_factory: pytest.TempPathFactory) -> SharedDatasetLoader:
    return shared_dataset_loader(shared_root(tmp_path_factory))
