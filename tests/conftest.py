import pytest

from scripts.make_sample_snapshots import SCENARIOS, make


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    out = tmp_path_factory.mktemp("snapshots")
    return {name: make(out, name, kind, inj, alert, truth, seed=100 + i)
            for i, (name, kind, inj, alert, truth) in enumerate(SCENARIOS)}
