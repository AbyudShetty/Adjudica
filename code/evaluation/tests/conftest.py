import sys
from pathlib import Path
from contextlib import closing

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.artifacts import load_requests
from evaluation.common import Schemas
from evaluation.evidence import Dataset

DATA = Path(__file__).resolve().parents[3] / "dataset"


@pytest.fixture(scope="module")
def schemas():
    return Schemas()


@pytest.fixture
def example(schemas):
    req = load_requests(DATA, "sample_marketing_requests.csv", schemas)["case_01"]
    with closing(Dataset(DATA)) as dataset:
        return dataset.case(req)
