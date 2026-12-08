import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
sys.path.insert(0, HERE)

DATA = os.environ.get("PYSQLCE_SAMPLES", os.path.join(HERE, "data"))


def sample(name: str) -> str:
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        pytest.skip("sample %s missing (run: python tests/fetch_samples.py)" % name)
    return path


@pytest.fixture
def northwind_path():
    return sample("Northwind.sdf")
