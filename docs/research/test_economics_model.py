"""Pytest coverage for Call_Helper Phase 11 3-tier unit-economics engine."""

from __future__ import annotations

import pytest

from economics_model import (
    DEFAULT_MAU,
    G711_BIDIR_KB_PER_MIN,
    KB_PER_GB,
    OPUS_BIDIR_KB_PER_MIN,
    TIER3_REGIMES,
    CohortScenario,
    render_markdown_report,
    simulate_cohort,
    solve_breakeven,
)


def test_measured_opus_bandwidth_and_tier1_zero_cost():
    assert OPUS_BIDIR_KB_PER_MIN == pytest.approx(595.3, rel=1e-4)
    assert G711_BIDIR_KB_PER_MIN / OPUS_BIDIR_KB_PER_MIN == pytest.approx(1.97, abs=0.02)

    # 100% IP offload & 100% Tier 1 Offline LAN => zero bandwidth and zero carrier spend
    res = simulate_cohort(
        CohortScenario(
            mau=DEFAULT_MAU,
            ip_offload_ratio=1.0,
            tier1_share_of_ip=1.0,
            did_pooling_ratio=10,
        )
    )
    assert res.tier1_minutes == pytest.approx(DEFAULT_MAU * 300.0)
    assert res.tier2_minutes == 0.0
    assert res.tier3_minutes == 0.0
    assert res.tier1_cost_inr == 0.0
    assert res.tier2_bandwidth_cost_inr == 0.0
    assert res.tier3_carrier_cost_inr == 0.0
    assert res.total_monthly_cost_inr == pytest.approx(res.did_pool_cost_inr + res.fixed_infra_cost_inr)


def test_tier2_bandwidth_formula_exact():
    sc = CohortScenario(
        mau=1000,
        minutes_per_mau=100.0,
        ip_offload_ratio=1.0,
        tier1_share_of_ip=0.0,
        turn_relay_fraction=0.25,
        egress_cost_per_gb_inr=4.0,
    )
    res = simulate_cohort(sc)
    expected_gb = 100_000.0 * 1.25 * (OPUS_BIDIR_KB_PER_MIN / KB_PER_GB)
    assert res.tier2_egress_gb == pytest.approx(expected_gb, rel=1e-9)
    assert res.tier2_bandwidth_cost_inr == pytest.approx(expected_gb * 4.0, rel=1e-9)


def test_monotonicity_offload_pooling_and_tier3_rates():
    # Higher IP offload strictly reduces total cost (when tier3_rate > tier2 unit cost)
    c50 = simulate_cohort(CohortScenario(ip_offload_ratio=0.50, tier3_rate_inr=0.15)).total_monthly_cost_inr
    c70 = simulate_cohort(CohortScenario(ip_offload_ratio=0.70, tier3_rate_inr=0.15)).total_monthly_cost_inr
    c85 = simulate_cohort(CohortScenario(ip_offload_ratio=0.85, tier3_rate_inr=0.15)).total_monthly_cost_inr
    assert c50 > c70 > c85

    # Higher DID pooling strictly reduces DID spend
    d1 = simulate_cohort(CohortScenario(did_pooling_ratio=1)).did_pool_cost_inr
    d10 = simulate_cohort(CohortScenario(did_pooling_ratio=10)).did_pool_cost_inr
    d25 = simulate_cohort(CohortScenario(did_pooling_ratio=25)).did_pool_cost_inr
    d50 = simulate_cohort(CohortScenario(did_pooling_ratio=50)).did_pool_cost_inr
    assert d1 > d10 > d25 > d50
    assert d1 == pytest.approx(250_000.0)
    assert d25 == pytest.approx(10_000.0)

    # Lower Tier 3 termination rate strictly reduces total cost
    r_ret = simulate_cohort(CohortScenario(tier3_rate_inr=TIER3_REGIMES["retail_api"]["rate_inr_per_min"])).total_monthly_cost_inr
    r_agg = simulate_cohort(CohortScenario(tier3_rate_inr=TIER3_REGIMES["wholesale_aggregator"]["rate_inr_per_min"])).total_monthly_cost_inr
    r_vno = simulate_cohort(CohortScenario(tier3_rate_inr=TIER3_REGIMES["ul_vno_carriage_floor"]["rate_inr_per_min"])).total_monthly_cost_inr
    assert r_ret > r_agg > r_vno


def test_breakeven_exact_mathematical_closure():
    sc = CohortScenario(
        mau=10_000,
        ip_offload_ratio=0.85,
        tier3_rate_inr=0.09,
        did_pooling_ratio=25,
    )
    res = simulate_cohort(sc)
    be = solve_breakeven(sc, ad_ecpm_inr=100.0, b2b_net_margin_inr=165.0, ad_rev_per_mau_inr=6.0, target_arpu_per_mau_inr=15.0)

    # Ads-only closure
    ad_revenue = sc.mau * (be["ad_impressions_per_mau_month"] / 1000.0) * 100.0
    assert ad_revenue == pytest.approx(res.total_monthly_cost_inr, abs=0.50)

    # B2B-only closure
    b2b_revenue = (be["b2b_penetration_pct"] / 100.0) * sc.mau * 165.0
    assert b2b_revenue == pytest.approx(res.total_monthly_cost_inr, abs=1.0)
    assert be["b2b_users_needed"] * 165.0 == pytest.approx(res.total_monthly_cost_inr, abs=0.05)

    # Hybrid ads + B2B closure
    hybrid_revenue = sc.mau * 6.0 + be["hybrid_b2b_users_needed"] * 165.0
    assert hybrid_revenue == pytest.approx(res.total_monthly_cost_inr, abs=0.05)

    # Min IP offload closure against target ARPU = ₹15/MAU
    if be["breakeven_ip_offload_pct"] is not None:
        r_be = be["breakeven_ip_offload_pct"] / 100.0
        check = simulate_cohort(
            CohortScenario(
                mau=sc.mau,
                ip_offload_ratio=r_be,
                tier3_rate_inr=sc.tier3_rate_inr,
                did_pooling_ratio=sc.did_pooling_ratio,
            )
        )
        assert check.cost_per_mau_inr <= 15.05


def test_edge_cases_and_validation():
    # 0% IP offload (100% PSTN)
    all_pstn = simulate_cohort(CohortScenario(mau=100, ip_offload_ratio=0.0, tier3_rate_inr=0.35, did_pooling_ratio=1))
    assert all_pstn.tier1_minutes == 0.0
    assert all_pstn.tier2_minutes == 0.0
    assert all_pstn.tier3_carrier_cost_inr == pytest.approx(100 * 300.0 * 0.35)

    # Unviable target ARPU returns None for breakeven_ip_offload_pct
    be_unviable = solve_breakeven(
        CohortScenario(mau=1000, ip_offload_ratio=0.85, tier3_rate_inr=0.38, did_pooling_ratio=1),
        target_arpu_per_mau_inr=5.0,
    )
    assert be_unviable["breakeven_ip_offload_pct"] is None

    # Invalid inputs raise ValueError
    with pytest.raises(ValueError):
        CohortScenario(mau=0)
    with pytest.raises(ValueError):
        CohortScenario(ip_offload_ratio=1.2)
    with pytest.raises(ValueError):
        CohortScenario(did_pooling_ratio=0)
    with pytest.raises(ValueError):
        CohortScenario(tier3_rate_inr=-0.1)


def test_render_markdown_report_contains_required_sections():
    md = render_markdown_report(10_000)
    for heading in (
        "## 1. Measured Lab Inputs & Model Assumptions",
        "## 2. Monthly Cost Matrix — 10,000 MAU",
        "## 3. Dynamic Number Pooling Sensitivity",
        "## 4. Break-Even Funding Levers",
        "## 5. Key Strategic Takeaways",
    ):
        assert heading in md
    assert "595.3 KB/min" in md
    assert "25:1" in md
    assert "₹0.06/min" in md
    assert "₹0.38/min" in md
