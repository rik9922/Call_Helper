#!/usr/bin/env python3
"""
Call_Helper Phase 11 — Reproducible 3-Tier Unit-Economics Break-Even Engine.

Models monthly infrastructure, bandwidth, DID pooling, and carrier termination
costs vs. ad/B2B subsidy revenue per 10,000 active SIM-less users (MAU) in India.

Bandwidth inputs are anchored directly to live measurements recorded in
`docs/research/lab-viability-report.md` (Section 1.1). Commercial hosting,
ad eCPM, DID rental, and B2B pricing parameters are illustrative planning
estimates and are clearly labeled as such in generated reports.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
from typing import Any

# -------------------- Measured Lab Constants (lab-viability-report.md §1.1) --------------------

OPUS_PAYLOAD_KBPS_TX = 24.54
OPUS_PAYLOAD_KBPS_RX = 24.66
OPUS_WIRE_KBPS_TX = 40.61
OPUS_WIRE_KBPS_RX = 40.66
OPUS_BIDIR_KB_PER_MIN = 595.3  # KiB/min incl. 40 B IPv4+UDP+RTP overhead (~0.58 MiB/min)
G711_BIDIR_KB_PER_MIN = 1171.9  # RFC 3551 deterministic baseline (160 B / 20 ms)
OPUS_G711_EFFICIENCY_RATIO = round(G711_BIDIR_KB_PER_MIN / OPUS_BIDIR_KB_PER_MIN, 2)

KB_PER_GB = 1024.0 * 1024.0  # Binary GiB convention matching lab-viability-report.md
OPUS_BIDIR_GB_PER_MIN = OPUS_BIDIR_KB_PER_MIN / KB_PER_GB
G711_BIDIR_GB_PER_MIN = G711_BIDIR_KB_PER_MIN / KB_PER_GB

# -------------------- Illustrative India Planning Defaults --------------------

DEFAULT_MAU = 10_000
DEFAULT_MINUTES_PER_MAU = 300.0
DEFAULT_TIER1_SHARE_OF_IP = 0.15  # 15% of IP minutes occur on zero-internet Offline LAN
DEFAULT_TURN_RELAY_FRACTION = 0.20  # 20% of Tier 2 minutes traverse Coturn TURN relay
DEFAULT_EGRESS_COST_PER_GB_INR = 4.00  # Self-hosted India VPS/coloc egress (hyperscaler ~₹7.50/GB)
HYPERSCALER_EGRESS_COST_PER_GB_INR = 7.50
DEFAULT_DID_MONTHLY_COST_INR = 25.00  # Per virtual DID/month (estimate)
DEFAULT_FIXED_INFRA_PER_MAU_INR = 1.50  # Signaling, PostgreSQL, Redis, push, ops (₹15,000 / 10k MAU)

# Tier 3 India termination regimes (₹/min)
TIER3_REGIMES: dict[str, dict[str, Any]] = {
    "retail_api": {
        "label": "Retail SIP API (₹0.38/min)",
        "rate_inr_per_min": 0.38,
        "notes": "Midpoint of ₹0.35–0.40/min retail cloud SIP API (lab mock = ₹0.35/min)",
    },
    "wholesale_aggregator": {
        "label": "Wholesale Aggregator (₹0.15/min)",
        "rate_inr_per_min": 0.15,
        "notes": "Illustrative bulk licensed SIP aggregator rate in India",
    },
    "ul_vno_partner_all_in": {
        "label": "UL-VNO Partner All-In (₹0.09/min)",
        "rate_inr_per_min": 0.09,
        "notes": "TRAI 2026 NLD carriage ceiling (₹0.06/min) + ₹0.03/min transit/interconnect ops",
    },
    "ul_vno_carriage_floor": {
        "label": "TRAI 2026 Carriage Floor (₹0.06/min)",
        "rate_inr_per_min": 0.06,
        "notes": "Bill-and-Keep ₹0.00 MTC + TRAI Nov 30, 2026 NLD ceiling (eff. Jan 1, 2027)",
    },
}

DEFAULT_OFFLOAD_RATIOS = (0.50, 0.70, 0.85)
DEFAULT_POOLING_RATIOS = (1, 10, 25, 50)
DEFAULT_AD_ECPMS_INR = (60.0, 100.0, 150.0)


@dataclass(frozen=True)
class CohortScenario:
    """Parameters defining a monthly SIM-less calling cohort simulation."""

    mau: int = DEFAULT_MAU
    minutes_per_mau: float = DEFAULT_MINUTES_PER_MAU
    ip_offload_ratio: float = 0.85
    tier1_share_of_ip: float = DEFAULT_TIER1_SHARE_OF_IP
    turn_relay_fraction: float = DEFAULT_TURN_RELAY_FRACTION
    tier3_rate_inr: float = 0.15
    did_pooling_ratio: int = 10
    did_monthly_cost_inr: float = DEFAULT_DID_MONTHLY_COST_INR
    egress_cost_per_gb_inr: float = DEFAULT_EGRESS_COST_PER_GB_INR
    fixed_infra_per_mau_inr: float = DEFAULT_FIXED_INFRA_PER_MAU_INR
    opus_bidir_kb_per_min: float = OPUS_BIDIR_KB_PER_MIN

    def __post_init__(self) -> None:
        if self.mau <= 0:
            raise ValueError("mau must be > 0")
        if self.minutes_per_mau < 0:
            raise ValueError("minutes_per_mau must be >= 0")
        if not (0.0 <= self.ip_offload_ratio <= 1.0):
            raise ValueError("ip_offload_ratio must be in [0, 1]")
        if not (0.0 <= self.tier1_share_of_ip <= 1.0):
            raise ValueError("tier1_share_of_ip must be in [0, 1]")
        if not (0.0 <= self.turn_relay_fraction <= 1.0):
            raise ValueError("turn_relay_fraction must be in [0, 1]")
        if self.tier3_rate_inr < 0:
            raise ValueError("tier3_rate_inr must be >= 0")
        if self.did_pooling_ratio < 1:
            raise ValueError("did_pooling_ratio must be >= 1")
        if self.did_monthly_cost_inr < 0:
            raise ValueError("did_monthly_cost_inr must be >= 0")
        if self.egress_cost_per_gb_inr < 0:
            raise ValueError("egress_cost_per_gb_inr must be >= 0")
        if self.fixed_infra_per_mau_inr < 0:
            raise ValueError("fixed_infra_per_mau_inr must be >= 0")
        if self.opus_bidir_kb_per_min <= 0:
            raise ValueError("opus_bidir_kb_per_min must be > 0")


@dataclass(frozen=True)
class CohortResult:
    """Monthly cohort cost breakdown across all 3 tiers plus DID & fixed infra."""

    mau: int
    total_minutes: float
    tier1_minutes: float
    tier2_minutes: float
    tier3_minutes: float
    dids_required: int
    tier2_egress_gb: float
    tier1_cost_inr: float
    tier2_bandwidth_cost_inr: float
    tier3_carrier_cost_inr: float
    did_pool_cost_inr: float
    fixed_infra_cost_inr: float
    total_monthly_cost_inr: float
    cost_per_mau_inr: float
    effective_cost_per_min_inr: float


def simulate_cohort(scenario: CohortScenario) -> CohortResult:
    """Compute exact monthly costs for a cohort across Tiers 1, 2, and 3."""
    total_minutes = scenario.mau * scenario.minutes_per_mau
    ip_minutes = total_minutes * scenario.ip_offload_ratio
    tier1_minutes = ip_minutes * scenario.tier1_share_of_ip
    tier2_minutes = ip_minutes - tier1_minutes
    tier3_minutes = total_minutes - ip_minutes

    # Tier 1 (Offline LAN): strictly ₹0.00/min (zero server egress, zero TURN, zero carrier)
    tier1_cost = 0.0

    # Tier 2 (Internet/ENUM/Guest): B2BUA server egress once + Coturn relay hop on turn_relay_fraction
    gb_per_min = scenario.opus_bidir_kb_per_min / KB_PER_GB
    tier2_egress_gb = tier2_minutes * (1.0 + scenario.turn_relay_fraction) * gb_per_min
    tier2_bw_cost = tier2_egress_gb * scenario.egress_cost_per_gb_inr

    # Tier 3 (Real Wi-Fi-to-SIM fallback)
    tier3_cost = tier3_minutes * scenario.tier3_rate_inr

    # Dynamic DID pooling (round up to whole virtual numbers)
    dids_required = math.ceil(scenario.mau / scenario.did_pooling_ratio)
    did_pool_cost = dids_required * scenario.did_monthly_cost_inr

    # Shared signaling/DB/ops infra
    fixed_infra_cost = scenario.mau * scenario.fixed_infra_per_mau_inr

    total_cost = tier1_cost + tier2_bw_cost + tier3_cost + did_pool_cost + fixed_infra_cost
    cost_per_mau = total_cost / scenario.mau
    eff_per_min = (total_cost / total_minutes) if total_minutes > 0 else 0.0

    return CohortResult(
        mau=scenario.mau,
        total_minutes=total_minutes,
        tier1_minutes=tier1_minutes,
        tier2_minutes=tier2_minutes,
        tier3_minutes=tier3_minutes,
        dids_required=dids_required,
        tier2_egress_gb=tier2_egress_gb,
        tier1_cost_inr=tier1_cost,
        tier2_bandwidth_cost_inr=tier2_bw_cost,
        tier3_carrier_cost_inr=tier3_cost,
        did_pool_cost_inr=did_pool_cost,
        fixed_infra_cost_inr=fixed_infra_cost,
        total_monthly_cost_inr=total_cost,
        cost_per_mau_inr=cost_per_mau,
        effective_cost_per_min_inr=eff_per_min,
    )


def solve_breakeven(
    scenario: CohortScenario,
    *,
    ad_ecpm_inr: float = 100.0,
    b2b_gross_price_inr: float = 199.0,
    b2b_net_margin_inr: float = 165.0,
    ad_rev_per_mau_inr: float = 6.0,
    target_arpu_per_mau_inr: float = 15.0,
) -> dict[str, Any]:
    """Solve exact funding break-even levers for a simulated cohort."""
    if ad_ecpm_inr <= 0:
        raise ValueError("ad_ecpm_inr must be > 0")
    if b2b_net_margin_inr <= 0:
        raise ValueError("b2b_net_margin_inr must be > 0")
    if ad_rev_per_mau_inr < 0:
        raise ValueError("ad_rev_per_mau_inr must be >= 0")

    res = simulate_cohort(scenario)
    total_cost = res.total_monthly_cost_inr

    # 1. Ads-only lever: impressions per MAU per month needed at given eCPM (₹ per 1,000 impressions)
    ad_impressions_per_mau = (res.cost_per_mau_inr / ad_ecpm_inr) * 1000.0

    # 2. B2B-only lever: 1 paying B2B user (net margin ₹/mo after GST/billing/static DID) subsidizing N MAUs
    b2b_users_needed = total_cost / b2b_net_margin_inr
    b2b_users_ceil = math.ceil(b2b_users_needed)
    b2b_penetration_pct = (b2b_users_needed / scenario.mau) * 100.0
    subsidy_ratio_total_mau = scenario.mau / b2b_users_needed if b2b_users_needed > 0 else math.inf

    # 3. Hybrid lever: opt-in ads contributing ad_rev_per_mau_inr + B2B covering remaining deficit
    residual_after_ads = max(0.0, total_cost - (scenario.mau * ad_rev_per_mau_inr))
    hybrid_b2b_users = residual_after_ads / b2b_net_margin_inr
    hybrid_b2b_penetration_pct = (hybrid_b2b_users / scenario.mau) * 100.0

    # 4. Minimum IP offload ratio needed so cost/MAU <= target_arpu_per_mau_inr
    #    cost_per_mau(r) = fixed_plus_did + minutes_per_mau * [r * ip_unit + (1 - r) * tier3_rate]
    dids_cost_per_mau = res.did_pool_cost_inr / scenario.mau
    base_fixed_per_mau = scenario.fixed_infra_per_mau_inr + dids_cost_per_mau
    gb_per_min = scenario.opus_bidir_kb_per_min / KB_PER_GB
    ip_unit_cost = (
        (1.0 - scenario.tier1_share_of_ip)
        * (1.0 + scenario.turn_relay_fraction)
        * gb_per_min
        * scenario.egress_cost_per_gb_inr
    )
    available_var_per_min = (
        (target_arpu_per_mau_inr - base_fixed_per_mau) / scenario.minutes_per_mau
        if scenario.minutes_per_mau > 0
        else 0.0
    )
    denom = scenario.tier3_rate_inr - ip_unit_cost
    if denom <= 0:
        min_ip_offload_pct: float | None = 0.0 if available_var_per_min >= ip_unit_cost else None
    else:
        raw_r = (scenario.tier3_rate_inr - available_var_per_min) / denom
        if raw_r > 1.0:
            min_ip_offload_pct = None
        else:
            min_ip_offload_pct = max(0.0, raw_r) * 100.0

    return {
        "cohort_cost_inr": round(total_cost, 2),
        "cost_per_mau_inr": round(res.cost_per_mau_inr, 2),
        "ad_ecpm_inr": ad_ecpm_inr,
        "ad_impressions_per_mau_month": round(ad_impressions_per_mau, 4),
        "b2b_gross_price_inr": b2b_gross_price_inr,
        "b2b_net_margin_inr": b2b_net_margin_inr,
        "b2b_users_needed": round(b2b_users_needed, 4),
        "b2b_users_ceil": b2b_users_ceil,
        "b2b_penetration_pct": round(b2b_penetration_pct, 4),
        "b2b_subsidy_ratio_1_to_n": round(subsidy_ratio_total_mau, 2),
        "ad_rev_per_mau_inr": ad_rev_per_mau_inr,
        "hybrid_b2b_users_needed": round(hybrid_b2b_users, 4),
        "hybrid_b2b_penetration_pct": round(hybrid_b2b_penetration_pct, 4),
        "target_arpu_per_mau_inr": target_arpu_per_mau_inr,
        "breakeven_ip_offload_pct": round(min_ip_offload_pct, 2) if min_ip_offload_pct is not None else None,
    }


def _fmt_inr(value: float) -> str:
    return f"₹{value:,.2f}"


def render_markdown_report(mau: int = DEFAULT_MAU) -> str:
    """Generate verified Markdown report covering 3-tier cost, pooling, and break-even levers."""
    lines: list[str] = [
        "# Call_Helper Unit-Economics & Break-Even Report (10,000 SIM-less MAU)",
        "",
        "- **Date:** 2026-12-26",
        "- **Track:** Unit Economics | Regulatory Pricing Sensitivity",
        "- **Status:** Verified via `docs/research/economics_model.py` + `test_economics_model.py`",
        "- **Source of Truth:** Reproducible simulation (`python3 docs/research/economics_model.py --write-report docs/research/unit-economics-report.md`)",
        "",
        "> **Transparency Note:** Only the **Opus bandwidth** (`595.3 KiB/min`, `1.97×` efficiency vs. G.711) and **lab mock rate** (`₹0.35/min`) come directly from our local stack. Cloud egress, DID rental, fixed compute, wholesale aggregator rates, ad eCPM, and B2B SaaS pricing are **illustrative planning estimates** (not vendor quotes). TRAI's `₹0.06/min` NLD carriage ceiling reflects the November 30, 2026 interconnection amendment effective January 1, 2027.",
        "",
        "## 1. Measured Lab Inputs & Model Assumptions",
        "",
        "| Parameter | Value | Basis |",
        "| --- | --- | --- |",
        f"| Cohort size (`mau`) | **{mau:,} active SIM-less users** | Baseline planning cohort |",
        f"| Monthly voice usage / MAU | **{DEFAULT_MINUTES_PER_MAU:.0f} min/MAU** ({mau * DEFAULT_MINUTES_PER_MAU / 1e6:.1f}M min/mo) | Planning assumption |",
        f"| Opus bidirectional wire volume | **`{OPUS_BIDIR_KB_PER_MIN:.1f} KB/min`** (`{OPUS_PAYLOAD_KBPS_TX:.2f}/{OPUS_PAYLOAD_KBPS_RX:.2f} kbps` payload; `{OPUS_WIRE_KBPS_TX:.2f}/{OPUS_WIRE_KBPS_RX:.2f} kbps` wire) | **Measured** (`lab-viability-report.md` §1.1) |",
        f"| G.711 PCMU comparison | `{G711_BIDIR_KB_PER_MIN:.1f} KB/min` (**{OPUS_G711_EFFICIENCY_RATIO:.2f}×** heavier than Opus) | RFC 3551 deterministic |",
        f"| Tier 1 share of IP minutes | **{DEFAULT_TIER1_SHARE_OF_IP * 100:.0f}%** (₹0.00/min, zero server egress) | Offline LAN prototype |",
        f"| Tier 2 Coturn TURN relay share | **{DEFAULT_TURN_RELAY_FRACTION * 100:.0f}%** (adds 1× relay egress hop) | Estimate (NAT/corporate Wi-Fi) |",
        f"| Server bandwidth egress | **₹{DEFAULT_EGRESS_COST_PER_GB_INR:.2f}/GiB** *(hyperscaler sensitivity: ₹{HYPERSCALER_EGRESS_COST_PER_GB_INR:.2f}/GiB)* | Estimate (India VPS/coloc) |",
        f"| Virtual DID rental (static 1:1) | **₹{DEFAULT_DID_MONTHLY_COST_INR:.2f}/DID/month** | Estimate (Indian virtual DID) |",
        f"| Signaling / DB / ops fixed infra | **₹{DEFAULT_FIXED_INFRA_PER_MAU_INR:.2f}/MAU/month** (`{_fmt_inr(mau * DEFAULT_FIXED_INFRA_PER_MAU_INR)}/mo`) | Estimate (amortised) |",
        "",
        "## 2. Monthly Cost Matrix — 10,000 MAU (IP Offload × Tier 3 Regime)",
        "",
        "*Assumes **10:1 dynamic DID pooling** (`1,000` DIDs = `₹25,000/mo`), `300 min/MAU/mo`, `15%` of IP minutes on Tier 1 Offline LAN, `20%` of Tier 2 on Coturn TURN, and `₹4.00/GiB` self-hosted egress.*",
        "",
        "| Tier 3 Regime | IP Offload | Tier 1 (LAN) | Tier 2 (IP+TURN) | Tier 3 (PSTN) | DID Pool (10:1) | Fixed Infra | Total / Month | **Cost / MAU** |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for key in ("retail_api", "wholesale_aggregator", "ul_vno_partner_all_in", "ul_vno_carriage_floor"):
        reg = TIER3_REGIMES[key]
        for offload in DEFAULT_OFFLOAD_RATIOS:
            sc = CohortScenario(
                mau=mau,
                ip_offload_ratio=offload,
                tier3_rate_inr=reg["rate_inr_per_min"],
                did_pooling_ratio=10,
            )
            r = simulate_cohort(sc)
            lines.append(
                f"| {reg['label']} | **{offload * 100:.0f}%** | ₹0.00 | {_fmt_inr(r.tier2_bandwidth_cost_inr)} | "
                f"{_fmt_inr(r.tier3_carrier_cost_inr)} | {_fmt_inr(r.did_pool_cost_inr)} | "
                f"{_fmt_inr(r.fixed_infra_cost_inr)} | {_fmt_inr(r.total_monthly_cost_inr)} | **{_fmt_inr(r.cost_per_mau_inr)}** |"
            )

    # Hyperscaler egress sensitivity callout (at 85% offload, wholesale ₹0.15/min)
    r_self = simulate_cohort(CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.15, egress_cost_per_gb_inr=DEFAULT_EGRESS_COST_PER_GB_INR))
    r_hyper = simulate_cohort(CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.15, egress_cost_per_gb_inr=HYPERSCALER_EGRESS_COST_PER_GB_INR))
    lines.extend([
        "",
        f"> **Bandwidth Sensitivity (85% IP offload, 2.55M IP min / 2.17M Tier 2 min):** Tier 2 egress is **`{r_self.tier2_egress_gb:,.1f} GiB/mo`** — costing **{_fmt_inr(r_self.tier2_bandwidth_cost_inr)}/mo** self-hosted (`₹4.00/GiB`) vs. **{_fmt_inr(r_hyper.tier2_bandwidth_cost_inr)}/mo** on hyperscaler egress (`₹7.50/GiB`). Switching from G.711 to our measured Opus saves **`{((G711_BIDIR_KB_PER_MIN - OPUS_BIDIR_KB_PER_MIN) / G711_BIDIR_KB_PER_MIN) * 100:.1f}%`** of media bandwidth.",
        "",
        "## 3. Dynamic Number Pooling Sensitivity (10,000 MAU)",
        "",
        "*Using `control-api`'s `pool_status` + `reclaim_idle_numbers()` lifecycle (Phase 2) at 85% IP offload and `₹0.15/min` wholesale aggregator rate:*",
        "",
        "| Pooling Ratio | DIDs Required | Monthly DID Spend | Savings vs. 1:1 Static | DID Cost / MAU | Total Cost / MAU |",
        "| --- | --- | --- | --- | --- | --- |",
    ])

    static_did_cost = simulate_cohort(CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.15, did_pooling_ratio=1)).did_pool_cost_inr
    for ratio in DEFAULT_POOLING_RATIOS:
        r = simulate_cohort(CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.15, did_pooling_ratio=ratio))
        savings = static_did_cost - r.did_pool_cost_inr
        lines.append(
            f"| **{ratio}:1** {'*(static)*' if ratio == 1 else '*(pooled)*'} | {r.dids_required:,} | "
            f"{_fmt_inr(r.did_pool_cost_inr)} | {_fmt_inr(savings)} | "
            f"{_fmt_inr(r.did_pool_cost_inr / mau)} | **{_fmt_inr(r.cost_per_mau_inr)}** |"
        )

    lines.extend([
        "",
        "## 4. Break-Even Funding Levers (85% IP Offload, 25:1 DID Pooling)",
        "",
        "*Evaluated at **25:1 dynamic pooling** (`400` DIDs = `₹10,000/mo` = `₹1.00/MAU`). B2B seat assumes **`₹199/mo`** gross price (`₹165/mo` net contribution margin after GST/billing/dedicated static DID). Hybrid lever pairs modest opt-in ads (`₹6.00/MAU/mo`) with B2B seats.*",
        "",
        "| Tier 3 Regime | Cost / MAU | Ads-Only Impr/MAU @ ₹60 eCPM | Ads-Only Impr/MAU @ ₹100 eCPM | Ads-Only Impr/MAU @ ₹150 eCPM | B2B-Only Seats (% of MAU) | 1 B2B Subsidizes N MAU | Hybrid B2B % (+₹6 Ads) | Min IP Offload for ₹15 ARPU |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ])

    for key in ("retail_api", "wholesale_aggregator", "ul_vno_partner_all_in", "ul_vno_carriage_floor"):
        reg = TIER3_REGIMES[key]
        sc = CohortScenario(
            mau=mau,
            ip_offload_ratio=0.85,
            tier3_rate_inr=reg["rate_inr_per_min"],
            did_pooling_ratio=25,
        )
        be60 = solve_breakeven(sc, ad_ecpm_inr=DEFAULT_AD_ECPMS_INR[0])
        be100 = solve_breakeven(sc, ad_ecpm_inr=DEFAULT_AD_ECPMS_INR[1])
        be150 = solve_breakeven(sc, ad_ecpm_inr=DEFAULT_AD_ECPMS_INR[2])
        min_off = f"**{be100['breakeven_ip_offload_pct']:.1f}%**" if be100["breakeven_ip_offload_pct"] is not None else ">100% (unviable)"
        lines.append(
            f"| {reg['label']} | **{_fmt_inr(be100['cost_per_mau_inr'])}** | "
            f"{be60['ad_impressions_per_mau_month']:.0f} | {be100['ad_impressions_per_mau_month']:.0f} | {be150['ad_impressions_per_mau_month']:.0f} | "
            f"{be100['b2b_users_ceil']:,} ({be100['b2b_penetration_pct']:.2f}%) | **1:{be100['b2b_subsidy_ratio_1_to_n']:.1f}** | "
            f"{be100['hybrid_b2b_penetration_pct']:.2f}% | {min_off} |"
        )

    be_vno = solve_breakeven(
        CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.09, did_pooling_ratio=25),
        ad_ecpm_inr=100.0,
    )
    be_agg = solve_breakeven(
        CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.15, did_pooling_ratio=25),
        ad_ecpm_inr=100.0,
    )
    be_ret = solve_breakeven(
        CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.38, did_pooling_ratio=25),
        ad_ecpm_inr=100.0,
    )

    r_ret_bw = simulate_cohort(CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.38, did_pooling_ratio=25))
    r_vno_bw = simulate_cohort(CohortScenario(mau=mau, ip_offload_ratio=0.85, tier3_rate_inr=0.09, did_pooling_ratio=25))
    bw_per_mau = r_vno_bw.tier2_bandwidth_cost_inr / mau
    bw_pct_ret = (r_ret_bw.tier2_bandwidth_cost_inr / r_ret_bw.total_monthly_cost_inr) * 100.0
    bw_pct_vno = (r_vno_bw.tier2_bandwidth_cost_inr / r_vno_bw.total_monthly_cost_inr) * 100.0

    lines.extend([
        "",
        "## 5. Key Strategic Takeaways",
        "",
        f"1. **Tier 1/2 IP Offload dominates unit economics:** At ₹0.38/min retail SIP API, `85%` IP offload still costs **{_fmt_inr(be_ret['cost_per_mau_inr'])}/MAU/mo** (requiring **{be_ret['breakeven_ip_offload_pct']:.1f}%** IP offload to fit inside a ₹15/MAU ARPU budget). Shifting to a **licensed UL-VNO partner (`₹0.09/min` all-in)** under TRAI's 2026 carriage ceiling cuts that to **{_fmt_inr(be_vno['cost_per_mau_inr'])}/MAU/mo**, making even **`{be_vno['breakeven_ip_offload_pct']:.1f}%`** IP offload viable at ₹15/MAU.",
        f"2. **Dynamic DID pooling eliminates static number drag:** Moving from 1:1 static DIDs (`₹2,50,000/mo` per 10k MAU) to **25:1 dynamic pooling** (`₹10,000/mo`) saves **`₹2,40,000/mo` (`₹24.00/MAU`)** — a **96% reduction** in DID carrying cost.",
        f"3. **B2B Verified-CLI subscriptions outperform ads alone:** At 85% IP offload + 25:1 pooling, a single paying B2B user (`₹199/mo` gross / `₹165/mo` net margin) subsidizes **~{be_agg['b2b_subsidy_ratio_1_to_n']:.1f} free SIM-less MAUs** on wholesale aggregator rates (`{be_agg['b2b_penetration_pct']:.2f}%` conversion) or **~{be_vno['b2b_subsidy_ratio_1_to_n']:.1f} free MAUs** on UL-VNO partner rates (`{be_vno['b2b_penetration_pct']:.2f}%` conversion). Pairing with `₹6/MAU` opt-in ads cuts required B2B conversion to **`{be_vno['hybrid_b2b_penetration_pct']:.2f}%`** (UL-VNO) / **`{be_agg['hybrid_b2b_penetration_pct']:.2f}%`** (aggregator).",
        f"4. **Opus keeps media egress modest:** Even at 2.17M Tier 2 min/month, server + TURN bandwidth is **{_fmt_inr(bw_per_mau)}/MAU/mo** (`{bw_pct_ret:.1f}%` of total cost on Retail SIP API, `{bw_pct_vno:.1f}%` on UL-VNO Partner All-In).",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Call_Helper 3-tier unit-economics break-even engine")
    parser.add_argument("--mau", type=int, default=DEFAULT_MAU)
    parser.add_argument("--write-report", default="", help="Write Markdown summary report to path")
    parser.add_argument("--json", action="store_true", help="Print JSON matrix to stdout")
    args = parser.parse_args()

    if args.write_report:
        md = render_markdown_report(args.mau)
        out = Path(args.write_report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(f"Wrote unit-economics report to {out} ({len(md)} bytes)")

    if args.json:
        matrix = []
        for key, reg in TIER3_REGIMES.items():
            for offload in DEFAULT_OFFLOAD_RATIOS:
                sc = CohortScenario(mau=args.mau, ip_offload_ratio=offload, tier3_rate_inr=reg["rate_inr_per_min"], did_pooling_ratio=25)
                matrix.append({
                    "regime": key,
                    "ip_offload_ratio": offload,
                    "result": asdict(simulate_cohort(sc)),
                    "breakeven": solve_breakeven(sc),
                })
        print(json.dumps(matrix, indent=2))
    elif not args.write_report:
        print(render_markdown_report(args.mau))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
