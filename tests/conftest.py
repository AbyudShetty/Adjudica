import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root on path

from campaign_agent.evidence import Dataset  # noqa: E402


@pytest.fixture(scope="session")
def ds():
    return Dataset()


@pytest.fixture(scope="session")
def sample_requests(ds):
    return {r.case_id: r for r in ds.requests("sample_marketing_requests.csv")}
