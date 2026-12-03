from __future__ import annotations

import pytest
from shared_datasets import SharedDatasetLoader, shared_dataset_loader, shared_root


@pytest.fixture(scope="session")
def shared_dataset(tmp_path_factory: pytest.TempPathFactory) -> SharedDatasetLoader:
    return shared_dataset_loader(shared_root(tmp_path_factory))
