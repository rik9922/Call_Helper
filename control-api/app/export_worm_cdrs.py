"""Gate 9 — WORM-style SHA-256 signed CDR audit bundle export & tamper-verification CLI.

Usage:
    python -m app.export_worm_cdrs --out /tmp/worm-export --days 30
    python -m app.export_worm_cdrs --verify /tmp/worm-export
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from psycopg import Connection

from app.db import init_pool


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.astimezone(timezone.utc).isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    return str(obj)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def export_worm_bundle(conn: Connection, out_dir: Path, *, days: int = 30) -> dict[str, Any]:
    """Export CDRs + joined call_legs into canonical JSONL with a SHA-256 manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "cdrs.jsonl"
    manifest_path = out_dir / "manifest.json"

    rows = conn.execute(
        """
        SELECT id, call_id, caller_account, caller_cli, callee_raw, callee_normalized,
               route_decision, attempted_route, final_route, failover_reason, failover_ms,
               sip_target, cost_per_min_inr, estimated_cost_inr, disposition,
               duration_sec, billsec, started_at, ended_at,
               orig_public_ip, term_public_ip, metadata
        FROM call_detail_records
        WHERE started_at >= NOW() - make_interval(days => %s)
        ORDER BY id ASC
        """,
        (max(1, int(days)),),
    ).fetchall()

    orig_ip_count = 0
    term_ip_count = 0
    with jsonl_path.open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            meta = r.get("metadata") or {}
            session_id = meta.get("call_session_id") if isinstance(meta, dict) else None
            legs: list[dict[str, Any]] = []
            if session_id:
                leg_rows = conn.execute(
                    """
                    SELECT leg_id, leg_type, route_decision, disposition, billsec, cost_inr,
                           started_at, answered_at, ended_at, hangup_cause
                    FROM call_legs
                    WHERE call_session_id = %s
                    ORDER BY created_at ASC, leg_id ASC
                    """,
                    (str(session_id),),
                ).fetchall()
                legs = [dict(lr) for lr in leg_rows]
            if r.get("orig_public_ip"):
                orig_ip_count += 1
            if r.get("term_public_ip"):
                term_ip_count += 1
            record = dict(r)
            record["legs"] = legs
            fh.write(json.dumps(record, sort_keys=True, separators=(",", ":"), default=_json_default) + "\n")

    digest = _sha256_file(jsonl_path)
    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "retention_policy": "DoT-12M-WORM-PREP",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": max(1, int(days)),
        "file": "cdrs.jsonl",
        "sha256": digest,
        "record_count": len(rows),
        "orig_ip_populated_count": orig_ip_count,
        "term_ip_populated_count": term_ip_count,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def verify_worm_bundle(out_dir: Path) -> tuple[bool, str]:
    """Verify SHA-256 digest and line count of an exported WORM CDR bundle."""
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.is_file():
        return False, f"Missing manifest.json in {out_dir}"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Invalid manifest.json: {exc}"

    data_file = out_dir / str(manifest.get("file") or "cdrs.jsonl")
    if not data_file.is_file():
        return False, f"Missing data file {data_file}"

    actual_sha = _sha256_file(data_file)
    expected_sha = str(manifest.get("sha256") or "")
    if actual_sha != expected_sha:
        return False, f"SHA-256 mismatch: expected={expected_sha} actual={actual_sha}"

    with data_file.open("r", encoding="utf-8") as fh:
        actual_count = sum(1 for line in fh if line.strip())
    expected_count = int(manifest.get("record_count", -1))
    if actual_count != expected_count:
        return False, f"Record count mismatch: expected={expected_count} actual={actual_count}"

    return True, (
        f"records={actual_count} orig_ip={manifest.get('orig_ip_populated_count', 0)} "
        f"term_ip={manifest.get('term_ip_populated_count', 0)} sha256={actual_sha[:16]}..."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Call_Helper Gate 9 WORM CDR Audit Export & Verifier")
    parser.add_argument("--out", type=Path, help="Output directory for cdrs.jsonl and manifest.json")
    parser.add_argument("--days", type=int, default=30, help="Lookback window in days (default: 30)")
    parser.add_argument("--verify", type=Path, help="Verify an existing WORM bundle directory")
    args = parser.parse_args(argv)

    if args.verify:
        ok, msg = verify_worm_bundle(args.verify)
        print(f"WORM_VERIFY_{'OK' if ok else 'FAIL'} {msg}")
        return 0 if ok else 1

    if not args.out:
        parser.error("Provide either --out <dir> or --verify <dir>")

    pool = init_pool()
    with pool.connection() as conn:
        manifest = export_worm_bundle(conn, args.out, days=args.days)
    print(json.dumps(manifest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
