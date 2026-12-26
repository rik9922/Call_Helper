---
name: telecom-research
description: >-
  Research SIP, Private ENUM, WebRTC, and STUN/TURN RFCs, Indian telecom
  regulations (TRAI/DoT UL-VNO, VoIP interconnect, toll-bypass rules), and
  unit economics, saving structured Markdown reports into docs/research/.
  Use when conducting architecture, standards, compliance, or cost R&D.
---

# Telecom Research Workflow

Use this workflow to produce rigorous, citation-backed R&D notes stored under `docs/research/`.

## 1. Scope the Research Question

Identify which track(s) apply:
- **Protocol / RFC Standards** — e.g., RFC 3261 (SIP), RFC 6116 (ENUM), RFC 7118 (SIP over WebSocket), RFC 8445 (ICE), RFC 8656 (TURN), RFC 8825/8826 (WebRTC), RFC 3550/3711 (RTP/SRTP).
- **Regulatory & Compliance (India focus)** — TRAI recommendations, DoT Unified License (UL) & UL-VNO guidelines, PSTN/App-to-App interconnect restrictions, toll-bypass prohibitions, lawful intercept / KYC obligations (and how they relate to SIM-less multi-number designs).
- **Unit Economics & Cost Modeling** — Break down per-minute / per-MAU costs for self-hosted vs managed SIP/TURN/media servers, PSTN termination rates, bandwidth egress (Opus bitrate × 2 directions), and free-tier / ₹0 local R&D boundaries.

## 2. Gather Primary Sources

Prioritize authoritative, primary references:
- IETF RFCs (`datatracker.ietf.org` / `rfc-editor.org`)
- Official regulatory publications (`trai.gov.in`, `dot.gov.in`)
- Upstream project docs (Kamailio, Asterisk, Coturn, SIP.js, W3C WebRTC)

Verify dates, section/RFC numbers, and explicitly flag any draft, superseded, or region-specific rule.

## 3. Write Structured Report to `docs/research/`

Save each report as `docs/research/YYYY-MM-DD-<slug>.md` using this template:

```markdown
# <Topic Title>

- **Date:** YYYY-MM-DD
- **Track:** Standards | Regulatory | Unit Economics | Architecture
- **Status:** Draft | Verified

## Executive Summary
Concise 3–5 bullet takeaway directly tied to Call_Helper's design.

## Key Findings & Technical Details
Detailed breakdown with tables, sequence diagrams (Mermaid if helpful), or calculations.

## Impact on Call_Helper Architecture
- What we can build now at ₹0 locally
- Design constraints / trade-offs
- Future production / licensing gates (if any)

## Open Questions & Next Verification Step
Concrete follow-ups or experiments to validate in the local lab.

## References
- Primary source title — URL / RFC / section number
```

## 4. Validate Before Finishing

- Confirm the file exists under `docs/research/` and follows naming convention.
- Check that no fabricated RFC sections, regulatory citations, or unverified pricing figures are presented as facts—mark estimates clearly.
- Ensure no secrets or paid service sign-up instructions violate the ₹0 rule in `GEMINI.md`.
