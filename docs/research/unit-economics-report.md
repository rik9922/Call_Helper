# Call_Helper Unit-Economics & Break-Even Report (10,000 SIM-less MAU)

- **Date:** 2026-12-26
- **Track:** Unit Economics | Regulatory Pricing Sensitivity
- **Status:** Verified via `docs/research/economics_model.py` + `test_economics_model.py`
- **Source of Truth:** Reproducible simulation (`python3 docs/research/economics_model.py --write-report docs/research/unit-economics-report.md`)

> **Transparency Note:** Only the **Opus bandwidth** (`595.3 KiB/min`, `1.97×` efficiency vs. G.711) and **lab mock rate** (`₹0.35/min`) come directly from our local stack. Cloud egress, DID rental, fixed compute, wholesale aggregator rates, ad eCPM, and B2B SaaS pricing are **illustrative planning estimates** (not vendor quotes). TRAI's `₹0.06/min` NLD carriage ceiling reflects the November 30, 2026 interconnection amendment effective January 1, 2027.

## 1. Measured Lab Inputs & Model Assumptions

| Parameter | Value | Basis |
| --- | --- | --- |
| Cohort size (`mau`) | **10,000 active SIM-less users** | Baseline planning cohort |
| Monthly voice usage / MAU | **300 min/MAU** (3.0M min/mo) | Planning assumption |
| Opus bidirectional wire volume | **`595.3 KB/min`** (`24.54/24.66 kbps` payload; `40.61/40.66 kbps` wire) | **Measured** (`lab-viability-report.md` §1.1) |
| G.711 PCMU comparison | `1171.9 KB/min` (**1.97×** heavier than Opus) | RFC 3551 deterministic |
| Tier 1 share of IP minutes | **15%** (₹0.00/min, zero server egress) | Offline LAN prototype |
| Tier 2 Coturn TURN relay share | **20%** (adds 1× relay egress hop) | Estimate (NAT/corporate Wi-Fi) |
| Server bandwidth egress | **₹4.00/GiB** *(hyperscaler sensitivity: ₹7.50/GiB)* | Estimate (India VPS/coloc) |
| Virtual DID rental (static 1:1) | **₹25.00/DID/month** | Estimate (Indian virtual DID) |
| Signaling / DB / ops fixed infra | **₹1.50/MAU/month** (`₹15,000.00/mo`) | Estimate (amortised) |

## 2. Monthly Cost Matrix — 10,000 MAU (IP Offload × Tier 3 Regime)

*Assumes **10:1 dynamic DID pooling** (`1,000` DIDs = `₹25,000/mo`), `300 min/MAU/mo`, `15%` of IP minutes on Tier 1 Offline LAN, `20%` of Tier 2 on Coturn TURN, and `₹4.00/GiB` self-hosted egress.*

| Tier 3 Regime | IP Offload | Tier 1 (LAN) | Tier 2 (IP+TURN) | Tier 3 (PSTN) | DID Pool (10:1) | Fixed Infra | Total / Month | **Cost / MAU** |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Retail SIP API (₹0.38/min) | **50%** | ₹0.00 | ₹3,474.46 | ₹570,000.00 | ₹25,000.00 | ₹15,000.00 | ₹613,474.46 | **₹61.35** |
| Retail SIP API (₹0.38/min) | **70%** | ₹0.00 | ₹4,864.24 | ₹342,000.00 | ₹25,000.00 | ₹15,000.00 | ₹386,864.24 | **₹38.69** |
| Retail SIP API (₹0.38/min) | **85%** | ₹0.00 | ₹5,906.58 | ₹171,000.00 | ₹25,000.00 | ₹15,000.00 | ₹216,906.58 | **₹21.69** |
| Wholesale Aggregator (₹0.15/min) | **50%** | ₹0.00 | ₹3,474.46 | ₹225,000.00 | ₹25,000.00 | ₹15,000.00 | ₹268,474.46 | **₹26.85** |
| Wholesale Aggregator (₹0.15/min) | **70%** | ₹0.00 | ₹4,864.24 | ₹135,000.00 | ₹25,000.00 | ₹15,000.00 | ₹179,864.24 | **₹17.99** |
| Wholesale Aggregator (₹0.15/min) | **85%** | ₹0.00 | ₹5,906.58 | ₹67,500.00 | ₹25,000.00 | ₹15,000.00 | ₹113,406.58 | **₹11.34** |
| UL-VNO Partner All-In (₹0.09/min) | **50%** | ₹0.00 | ₹3,474.46 | ₹135,000.00 | ₹25,000.00 | ₹15,000.00 | ₹178,474.46 | **₹17.85** |
| UL-VNO Partner All-In (₹0.09/min) | **70%** | ₹0.00 | ₹4,864.24 | ₹81,000.00 | ₹25,000.00 | ₹15,000.00 | ₹125,864.24 | **₹12.59** |
| UL-VNO Partner All-In (₹0.09/min) | **85%** | ₹0.00 | ₹5,906.58 | ₹40,500.00 | ₹25,000.00 | ₹15,000.00 | ₹86,406.58 | **₹8.64** |
| TRAI 2026 Carriage Floor (₹0.06/min) | **50%** | ₹0.00 | ₹3,474.46 | ₹90,000.00 | ₹25,000.00 | ₹15,000.00 | ₹133,474.46 | **₹13.35** |
| TRAI 2026 Carriage Floor (₹0.06/min) | **70%** | ₹0.00 | ₹4,864.24 | ₹54,000.00 | ₹25,000.00 | ₹15,000.00 | ₹98,864.24 | **₹9.89** |
| TRAI 2026 Carriage Floor (₹0.06/min) | **85%** | ₹0.00 | ₹5,906.58 | ₹27,000.00 | ₹25,000.00 | ₹15,000.00 | ₹72,906.58 | **₹7.29** |

> **Bandwidth Sensitivity (85% IP offload, 2.55M IP min / 2.17M Tier 2 min):** Tier 2 egress is **`1,476.6 GiB/mo`** — costing **₹5,906.58/mo** self-hosted (`₹4.00/GiB`) vs. **₹11,074.84/mo** on hyperscaler egress (`₹7.50/GiB`). Switching from G.711 to our measured Opus saves **`49.2%`** of media bandwidth.

## 3. Dynamic Number Pooling Sensitivity (10,000 MAU)

*Using `control-api`'s `pool_status` + `reclaim_idle_numbers()` lifecycle (Phase 2) at 85% IP offload and `₹0.15/min` wholesale aggregator rate:*

| Pooling Ratio | DIDs Required | Monthly DID Spend | Savings vs. 1:1 Static | DID Cost / MAU | Total Cost / MAU |
| --- | --- | --- | --- | --- | --- |
| **1:1** *(static)* | 10,000 | ₹250,000.00 | ₹0.00 | ₹25.00 | **₹33.84** |
| **10:1** *(pooled)* | 1,000 | ₹25,000.00 | ₹225,000.00 | ₹2.50 | **₹11.34** |
| **25:1** *(pooled)* | 400 | ₹10,000.00 | ₹240,000.00 | ₹1.00 | **₹9.84** |
| **50:1** *(pooled)* | 200 | ₹5,000.00 | ₹245,000.00 | ₹0.50 | **₹9.34** |

## 4. Break-Even Funding Levers (85% IP Offload, 25:1 DID Pooling)

*Evaluated at **25:1 dynamic pooling** (`400` DIDs = `₹10,000/mo` = `₹1.00/MAU`). B2B seat assumes **`₹199/mo`** gross price (`₹165/mo` net contribution margin after GST/billing/dedicated static DID). Hybrid lever pairs modest opt-in ads (`₹6.00/MAU/mo`) with B2B seats.*

| Tier 3 Regime | Cost / MAU | Ads-Only Impr/MAU @ ₹60 eCPM | Ads-Only Impr/MAU @ ₹100 eCPM | Ads-Only Impr/MAU @ ₹150 eCPM | B2B-Only Seats (% of MAU) | 1 B2B Subsidizes N MAU | Hybrid B2B % (+₹6 Ads) | Min IP Offload for ₹15 ARPU |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Retail SIP API (₹0.38/min) | **₹20.19** | 337 | 202 | 135 | 1,224 (12.24%) | **1:8.2** | 8.60% | **89.6%** |
| Wholesale Aggregator (₹0.15/min) | **₹9.84** | 164 | 98 | 66 | 597 (5.96%) | **1:16.8** | 2.33% | **73.3%** |
| UL-VNO Partner All-In (₹0.09/min) | **₹7.14** | 119 | 71 | 48 | 433 (4.33%) | **1:23.1** | 0.69% | **55.1%** |
| TRAI 2026 Carriage Floor (₹0.06/min) | **₹5.79** | 97 | 58 | 39 | 351 (3.51%) | **1:28.5** | 0.00% | **31.8%** |

## 5. Key Strategic Takeaways

1. **Tier 1/2 IP Offload dominates unit economics:** At ₹0.38/min retail SIP API, `85%` IP offload still costs **₹20.19/MAU/mo** (requiring **89.6%** IP offload to fit inside a ₹15/MAU ARPU budget). Shifting to a **licensed UL-VNO partner (`₹0.09/min` all-in)** under TRAI's 2026 carriage ceiling cuts that to **₹7.14/MAU/mo**, making even **`55.1%`** IP offload viable at ₹15/MAU.
2. **Dynamic DID pooling eliminates static number drag:** Moving from 1:1 static DIDs (`₹2,50,000/mo` per 10k MAU) to **25:1 dynamic pooling** (`₹10,000/mo`) saves **`₹2,40,000/mo` (`₹24.00/MAU`)** — a **96% reduction** in DID carrying cost.
3. **B2B Verified-CLI subscriptions outperform ads alone:** At 85% IP offload + 25:1 pooling, a single paying B2B user (`₹199/mo` gross / `₹165/mo` net margin) subsidizes **~16.8 free SIM-less MAUs** on wholesale aggregator rates (`5.96%` conversion) or **~23.1 free MAUs** on UL-VNO partner rates (`4.33%` conversion). Pairing with `₹6/MAU` opt-in ads cuts required B2B conversion to **`0.69%`** (UL-VNO) / **`2.33%`** (aggregator).
4. **Opus keeps media egress modest:** Even at 2.17M Tier 2 min/month, server + TURN bandwidth is **₹0.59/MAU/mo** (`2.9%` of total cost on Retail SIP API, `8.3%` on UL-VNO Partner All-In).
