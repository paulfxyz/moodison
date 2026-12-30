import datetime as dt

import pytest

from moodison import clock, db, seed


@pytest.fixture(autouse=True)
def frozen_clock():
    clock.freeze(dt.datetime(2026, 12, 30, 18, 0, tzinfo=dt.timezone.utc))
    yield
    clock.freeze(None)


@pytest.fixture
def con(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    monkeypatch.setenv("MOODISON_DB", path)
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture
def demo(con):
    seed.seed(con)
    return con
