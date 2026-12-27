# Call_Helper — Master Research, Audit & Architecture Program

- **Baseline Audited Commit:** `561148a` (`main`, tag `v1.0.0-sandbox-candidate`)
- **Program Status:** Stages 1–3 **Complete** AND **Gates 4, 5, 6, 7, 8, 9 (Local Software Compliance Prep), and 10 Implemented & Verified** (`v1.1.0` → `v2.0.0-release-candidate`). See [gate10-validation-report.md](../gate10-validation-report.md) for live evidence (`DEF-01`–`DEF-22` software defects closed).
- **Externally Gated Items:** Commercial PSTN/UL-VNO activation (`TRUNK_MODE=real_sip`) remains disabled pending Indian telecom counsel, UL-VNO/NSO MOU or DoT Regulatory Sandbox (`G.S.R. 905(E)`) order, DigiLocker eKYC, multi-OEM hardware matrix (Samsung/Pixel/API 26–32), and CERT-In VAPT.

## Master Deliverable Index (`DOC-01`–`DOC-10`)

| Doc | Deliverable | Purpose | Status |
| --- | --- | --- | --- |
| **DOC-01** | [PRODUCT_PROBLEM_AND_DOMAIN_DISCOVERY.md](PRODUCT_PROBLEM_AND_DOMAIN_DISCOVERY.md) | `E0`–`E4` revalidation, 10 environments, Scenarios A–F, normative boundaries, prioritization & strategy | Complete |
| **DOC-02** | [TELECOMMUNICATIONS_TECHNOLOGY_DEEP_RESEARCH.md](TELECOMMUNICATIONS_TECHNOLOGY_DEEP_RESEARCH.md) | Domains A–G deep research (SIP/RFC 8760, WebRTC, D2D matrix, Android, Chrome LNA, security, AI vs. FSM) | Complete |
| **DOC-03** | [IMPOSSIBLE_TO_POSSIBLE_RESEARCH_REGISTER.md](IMPOSSIBLE_TO_POSSIBLE_RESEARCH_REGISTER.md) | Constraint analysis & reframing for H1–H8 | Complete |
| **DOC-04** | [EXISTING_REPOSITORY_ARCHITECTURE_AUDIT.md](EXISTING_REPOSITORY_ARCHITECTURE_AUDIT.md) | Complete `561148a` audit, 11 Mermaid diagrams, `DEF-01`–`DEF-22`, 8 cross-component traces, 8-tier matrix | Complete |
| **DOC-05** | [ARCHITECTURE_ALTERNATIVES_AND_DECISIONS.md](ARCHITECTURE_ALTERNATIVES_AND_DECISIONS.md) | 14-domain tech matrix, Option A/B/C scorecard, `ADR-01`–`ADR-06`, rejected alternatives | Complete *(Gate 3 pending)* |
| **DOC-06** | [CALL_CONTINUITY_AND_ADAPTIVE_NETWORKING_RESEARCH.md](CALL_CONTINUITY_AND_ADAPTIVE_NETWORKING_RESEARCH.md) | Path-selection FSM, recovery taxonomy, 5-way continuity comparison, ARI CEL mechanics | Complete |
| **DOC-07** | [SECURITY_AND_REGULATORY_ASSESSMENT.md](SECURITY_AND_REGULATORY_ASSESSMENT.md) | STRIDE model, 5-layer identity, encryption boundaries, `G.S.R. 905(E)` & DoT/TRAI analysis | Complete |
| **DOC-08** | [PROOF_OF_CONCEPT_AND_VALIDATION_PLAN.md](PROOF_OF_CONCEPT_AND_VALIDATION_PLAN.md) | Gate 2 PoC summary, 20-scenario lab matrix, acceptance targets vs. evidence | Complete |
| **DOC-09** | [CALL_HELPER_MASTER_TECHNICAL_BLUEPRINT.md](CALL_HELPER_MASTER_TECHNICAL_BLUEPRINT.md) | Target 6-layer blueprint (Option B), component contracts, JSON/WSS schema, Alembic plan, prod topology | Complete *(Gate 3 pending)* |
| **DOC-10** | [PHASED_IMPLEMENTATION_ROADMAP.md](PHASED_IMPLEMENTATION_ROADMAP.md) | Gates 4–10 file-level roadmap, dependencies, migrations, CI, tests, rollback | Complete *(Gate 3 pending)* |

## Evidence & Proof-of-Concept Artifacts
- **Master Evidence Index:** [evidence/EV-06_evidence_index.md](evidence/EV-06_evidence_index.md) (`EV-01`–`EV-11`, all verified zero secrets)
- **Isolated PoC Scripts (`poc/`):**
  - `EXP-1`: [exp1_signed_lan_webrtc.py](poc/exp1_signed_lan_webrtc.py) → [EV-07](evidence/EV-07_exp1_signed_lan_webrtc.txt) (`PASS`)
  - `EXP-3`: [exp3_ari_bridge_swap.py](poc/exp3_ari_bridge_swap.py) → [EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt) (`PASS`)
  - `EXP-4`: [exp4_turn_tls_only.mjs](poc/exp4_turn_tls_only.mjs) → [EV-09](evidence/EV-09_exp4_turn_tls_only.txt) (`PASS`)
  - `EXP-5`: POCO F4 5G HW + WebRTC AAR inspection → [EV-10](evidence/EV-10_exp5_android_hw_and_webrtc_aar.txt) (`PASS`)
  - `EXP-6`: [exp6_atomic_pstn_budget_reservation.py](poc/exp6_atomic_pstn_budget_reservation.py) → [EV-11](evidence/EV-11_exp6_atomic_pstn_budget.txt) (`PASS`)
