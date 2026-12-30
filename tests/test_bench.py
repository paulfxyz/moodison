"""The 50,000-cell benchmark (slow: run with `pytest -m slow`). A smaller run is in the default suite."""
import pytest

from moodison import bench


def _check(r, cells):
    assert r["portfolio"]["cells"] >= cells
    assert r["allocator"]["allocated"] <= cells * 8.0 + 1e-6
    assert r["rollup"]["cards"] <= 10
    assert not r["check_errors"]


def test_bench_small(tmp_path):
    r = bench.run(str(tmp_path / "b.db"), cells=300, days=7)
    _check(r, 300)


@pytest.mark.slow
def test_bench_50k(tmp_path):
    r = bench.run(str(tmp_path / "b.db"), cells=50_000, days=14)
    _check(r, 50_000)
    assert r["facts_refresh_one_day_s"] < r["facts_rebuild_s"]      # incremental beats a rebuild
    assert r["portfolio_analyse_s"] < 30 and r["allocator_plan_s"] < 10
    print(r)
