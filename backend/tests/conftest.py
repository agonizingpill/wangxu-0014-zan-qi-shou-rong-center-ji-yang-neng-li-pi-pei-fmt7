import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.fake_db import FakeDB  # noqa: E402


@pytest.fixture
def db():
    return FakeDB()


@pytest.fixture
def conn(db):
    return db.connect()
