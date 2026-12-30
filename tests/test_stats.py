import pytest

from moodison import stats


def test_kill_table_matches_docs():
    assert [r["kill_at_caps"] for r in stats.kill_table()] == [2.0, 3.74, 5.3, 6.75, 8.15]
    got = [round(stats.kill_multiple(k), 2) for k in range(5)]
    assert got == pytest.approx([2.0, 3.74, 5.3, 6.75, 8.15], abs=0.01)


def test_p_cpa_above_rises_with_spend_and_falls_with_sales():
    assert stats.p_cpa_above(0, 26, 13) == pytest.approx(0.95, abs=0.005)
    assert stats.p_cpa_above(0, 40, 13) > stats.p_cpa_above(0, 20, 13)
    assert stats.p_cpa_above(3, 40, 13) < stats.p_cpa_above(0, 40, 13)
    assert stats.p_cpa_above(2, 30, 13) + stats.p_cpa_below(2, 30, 13) == pytest.approx(1.0)


def test_zero_sales_at_cap_is_common():
    # a cell exactly at cap shows no sale after one cap of spend about 37% of the time
    assert stats.p_zero_sales(14, 14) == pytest.approx(0.368, abs=0.001)


def test_cpa_decision_uses_matured_spend():
    d = stats.cpa_decision(0, matured_spend=10, total_spend=40, cap=14)
    assert d["decision"] in ("wait", "hold")
    d = stats.cpa_decision(0, matured_spend=30, total_spend=30, cap=14)
    assert d["decision"] == "kill"


def test_sample_size_and_mde():
    assert stats.sample_size(0.02, 0.03) == 3826
    n = stats.sample_size(0.02, 0.03)
    assert stats.mde(0.02, n) == pytest.approx(0.01, abs=0.0005)  # smallest detectable lift, in points
    v = stats.ab_test_verdict(0.02, 0.03, cpc=0.5, budget_left=1000)
    assert v["clicks_per_arm"] == 3826 and v["verdict"] != "affordable"


def test_beta_helpers():
    a, b = stats.beta_posterior(3, 100)
    assert (a, b) == (4, 146)
    lo, hi = stats.cvr_interval(3, 100)
    assert 0 < lo < 0.03 < hi < 0.1
    assert stats.beta_cdf(0.5, 2, 2) == pytest.approx(0.5)


def test_affordability():
    assert stats.affordable_cpc(9, 0.02) == pytest.approx(0.18)
    assert stats.required_cvr(1.04, 9) == pytest.approx(0.1156, abs=0.0001)
