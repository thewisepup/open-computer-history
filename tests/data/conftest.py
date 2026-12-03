from __future__ import annotations

import pytest
from shared_datasets import SharedDatasets, shared_datasets, shared_root


@pytest.fixture(scope="session")
def shared_dataset(tmp_path_factory: pytest.TempPathFactory) -> SharedDatasets:
    return shared_datasets(shared_root(tmp_path_factory))
