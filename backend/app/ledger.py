"""Append-only SHA-256 hash chain for complaint lifecycle events (Task 2).

Pure stdlib module with no SQL or HTTP dependencies.

Canonical hashing specification (HASH_VERSION = 1):
- Encoding: UTF-8
- Digest: lowercase hexadecimal SHA-256 (64 characters)
- Genesis previous hash: JSON `null` in row storage, literal string `"GENESIS"` in the digest preimage
- Canonical event content (`payload_json`):
    JSON object with keys sorted lexicographically, compact separators (`,`, `:`), `ensure_ascii=False`:
    {
      "actorRole": str,            # "staff" | "citizen" | "neighbour" | "inspector" | "system"
      "complaintId": str,          # public complaint ID (NCL-YYYY-XXXXXX)
      "createdAt": str,            # ISO 8601 UTC timestamp with milliseconds and trailing "Z"
      "detailsSha256": str,        # SHA-256 of raw UTF-8 `details` column text (tamper detection without PII leak)
      "eventId": str,              # unique event identifier (re_...)
      "eventType": str,            # stored event_type in resolution_events
      "hashVersion": 1,
      "metadata": dict,            # strictly allowlisted public-safe event metadata (no PII / URLs / notes)
      "noteSha256": str,           # SHA-256 of raw UTF-8 `note` column text (tamper detection without PII leak)
      "reasonCode": str | None,    # dispute reason code when applicable
      "roundNumber": int | None,   # resolution round number when applicable
      "seq": int                   # monotonic per-complaint sequence starting at 1
    }
- Digest preimage:
    `canonical_payload_json + "\\n" + (previous_event_hash if previous_event_hash is not None else "GENESIS")`
- `event_hash = hashlib.sha256(preimage.encode("utf-8")).hexdigest()`

This mechanism verifies that the recorded event history has not been silently altered after creation.
It does NOT by itself prove that a physical repair occurred.
"""

import hashlib
import json
from typing import Any

HASH_VERSION = 1
GENESIS_MARKER = "GENESIS"
RECEIPT_CLAIM_TEXT = (
    "This receipt verifies the recorded history has not been altered. "
    "It does not by itself prove the physical repair."
)
LEGACY_NOTICE_TEXT = (
    "Recorded before hash chaining; prior history is not cryptographically verified."
)

# Storage event types permitted in resolution_events (widened from Task 1 without breaking existing rows).
EVENT_TYPES = (
    "submitted",
    "assigned",
    "evidence_added",
    "status_changed",
    "closure_claimed",
    "citizen_confirmed",
    "citizen_cannot_confirm",
    "citizen_disputed",
    "dispute_upheld",
    "dispute_rejected",
    "provisionally_closed_unverified",
    "reopened",
    "verified",
    "neighbourhood_confirmation",
    "inspection_recorded",
    "evidence_integrity_checked",
    "integrity_flag_acknowledged",
    "legacy_history_boundary",
)

# Public receipt event type names (preserves Task 1 storage types while surfacing canonical Task 2 names).
PUBLIC_EVENT_TYPE_MAP = {
    "dispute_upheld": "supervisor_decision",
    "dispute_rejected": "supervisor_decision",
}

# Allowlist of non-sensitive metadata keys permitted inside the canonical hashed payload and public response.
PUBLIC_METADATA_KEYS = (
    "fromStatus",
    "toStatus",
    "fromVerification",
    "toVerification",
    "departmentCode",
    "reassigned",
    "hasAssignee",
    "evidenceId",
    "evidenceIds",
    "evidenceRole",
    "mediaType",
    "evidenceSha256",
    "verificationLevel",
    "decision",
    "reopen",
    "silenceMeansUnconfirmed",
    "unhashedEventCount",
    "status",
    "notice",
    "assessmentId",
    "algorithmVersion",
    "outcome",
    "ackId",
)

# Keys that must NEVER be placed in public metadata even if accidentally passed.
FORBIDDEN_KEYS = frozenset({
    "name", "displayName", "username", "email", "phone", "address", "note",
    "claim", "claimHash", "token", "uploadToken", "storageKey", "url", "gps",
    "lat", "lng", "description", "assignee", "actor", "staffPk", "residentId",
})


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sanitize_metadata(details: dict | None, event_type: str) -> dict:
    """Copy only explicitly allowlisted non-sensitive fields into hashed/public metadata."""
    out: dict[str, Any] = {}
    if isinstance(details, dict):
        for key in PUBLIC_METADATA_KEYS:
            if key in details and details[key] is not None:
                val = details[key]
                if key == "evidenceIds" and isinstance(val, list):
                    out[key] = [str(v) for v in val if isinstance(v, str)]
                elif isinstance(val, (str, int, float, bool)):
                    out[key] = val
    if event_type == "dispute_upheld":
        out.setdefault("decision", "uphold")
    elif event_type == "dispute_rejected":
        out.setdefault("decision", "reject")
    return out


def build_payload(
    *,
    event_id: str,
    complaint_id: str,
    seq: int,
    event_type: str,
    actor_role: str,
    round_number: int | None,
    reason_code: str | None,
    note: str,
    details_json: str,
    created_at: str,
    metadata: dict,
) -> dict:
    return {
        "actorRole": actor_role,
        "complaintId": complaint_id,
        "createdAt": created_at,
        "detailsSha256": sha256_text(details_json),
        "eventId": event_id,
        "eventType": event_type,
        "hashVersion": HASH_VERSION,
        "metadata": metadata,
        "noteSha256": sha256_text(note),
        "reasonCode": reason_code,
        "roundNumber": round_number,
        "seq": seq,
    }


def compute_event_hash(payload_json: str, prev_hash: str | None) -> str:
    prev_part = prev_hash if prev_hash is not None else GENESIS_MARKER
    return hashlib.sha256(f"{payload_json}\n{prev_part}".encode("utf-8")).hexdigest()


def public_event_type(stored_type: str) -> str:
    return PUBLIC_EVENT_TYPE_MAP.get(stored_type, stored_type)


def seal_event(
    *,
    event_id: str,
    complaint_id: str,
    seq: int,
    prev_hash: str | None,
    event_type: str,
    actor_role: str,
    round_number: int | None,
    reason_code: str | None,
    note: str,
    details_json: str,
    details_dict: dict | None,
    created_at: str,
) -> tuple[str, str]:
    """Compute (payload_json, event_hash) for a new append-only event."""
    metadata = sanitize_metadata(details_dict, event_type)
    payload = build_payload(
        event_id=event_id,
        complaint_id=complaint_id,
        seq=seq,
        event_type=event_type,
        actor_role=actor_role,
        round_number=round_number,
        reason_code=reason_code,
        note=note,
        details_json=details_json,
        created_at=created_at,
        metadata=metadata,
    )
    payload_json = canonical_json(payload)
    return payload_json, compute_event_hash(payload_json, prev_hash)


def _fail(
    *,
    complaint_id: str,
    verified_at: str,
    current_status: str,
    current_verification: str,
    verified_events: int,
    total_hashed: int,
    legacy_count: int,
    has_legacy_boundary: bool,
    events: list[dict],
    event_id: str | None,
    seq: int | None,
    reason: str,
    expected_prev_hash: str | None = None,
    stored_hash: str | None = None,
    recomputed_hash: str | None = None,
    chain_status: str = "tampered",
) -> dict:
    return {
        "complaintId": complaint_id,
        "verified": False,
        "chainStatus": chain_status,
        "hashAlgorithm": "SHA-256",
        "hashVersion": HASH_VERSION,
        "verifiedAt": verified_at,
        "status": current_status,
        "verification": current_verification,
        "verifiedEvents": verified_events,
        "totalEvents": total_hashed,
        "legacyUnverifiedEvents": legacy_count,
        "legacyHistoryPresent": legacy_count > 0 or has_legacy_boundary,
        "legacyNotice": LEGACY_NOTICE_TEXT if (legacy_count > 0 or has_legacy_boundary) else None,
        "claim": RECEIPT_CLAIM_TEXT,
        "failure": {
            "eventId": event_id,
            "seq": seq,
            "reason": reason,
            "expectedPrevHash": expected_prev_hash,
            "storedHash": stored_hash,
            "recomputedHash": recomputed_hash,
        },
        "events": events,
    }


def verify_event_chain(
    *,
    complaint_id: str,
    rows: list[dict],
    verified_at: str,
    current_status: str,
    current_verification: str,
) -> dict:
    """Independently verify a complaint's event chain from genesis to head.

    Stops at the first broken link and reports it accurately without repairing or modifying data.
    Pre-ledger rows (`hash_version is None`) are counted honestly as unverified legacy history.
    """
    legacy_rows = [r for r in rows if r.get("hash_version") is None]
    hashed_rows = [r for r in rows if r.get("hash_version") is not None]
    legacy_count = len(legacy_rows)
    has_legacy_boundary = any(r.get("event_type") == "legacy_history_boundary" for r in hashed_rows)

    if not hashed_rows:
        return _fail(
            complaint_id=complaint_id,
            verified_at=verified_at,
            current_status=current_status,
            current_verification=current_verification,
            verified_events=0,
            total_hashed=0,
            legacy_count=legacy_count,
            has_legacy_boundary=False,
            events=[],
            event_id=None,
            seq=None,
            reason=LEGACY_NOTICE_TEXT,
            chain_status="legacy_unhashed",
        )

    verified_timeline: list[dict] = []
    expected_prev: str | None = None
    expected_seq = 1

    for row in hashed_rows:
        event_id = row["event_id"]
        seq = row.get("seq")
        stored_prev = row.get("prev_hash")
        stored_hash = row.get("event_hash")
        stored_payload_json = row.get("payload_json")

        # 1. Sequence continuity
        if seq != expected_seq:
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason=f"Sequence mismatch: expected seq {expected_seq}, found {seq}.",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
            )

        # 2. Previous hash linkage
        if stored_prev != expected_prev:
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason="Previous event hash mismatch (chain continuity broken).",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
            )

        # 3. Stored payload & hash presence
        if not isinstance(stored_payload_json, str) or not isinstance(stored_hash, str):
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason="Missing canonical payload or stored event hash.",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
            )

        # 4. Canonical payload integrity vs stored columns (detects direct DB tampering of note/details/columns)
        try:
            stored_payload = json.loads(stored_payload_json)
        except ValueError:
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason="Stored canonical payload is not valid JSON.",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
            )

        if not isinstance(stored_payload, dict):
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason="Stored canonical payload must be a JSON object.",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
            )

        try:
            details_dict = json.loads(row.get("details") or "{}")
        except ValueError:
            details_dict = {}
        expected_metadata = sanitize_metadata(details_dict, row["event_type"])

        expected_payload = build_payload(
            event_id=event_id,
            complaint_id=complaint_id,
            seq=seq,
            event_type=row["event_type"],
            actor_role=row["actor_type"],
            round_number=row.get("round_number"),
            reason_code=row.get("reason_code"),
            note=row.get("note") or "",
            details_json=row.get("details") or "{}",
            created_at=row["created_at"],
            metadata=expected_metadata,
        )
        canonical_expected_json = canonical_json(expected_payload)
        recomputed_hash = compute_event_hash(canonical_expected_json, stored_prev)

        if stored_payload_json != canonical_expected_json:
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason="Event content does not match the canonical hash input (historical event tampered).",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
                recomputed_hash=recomputed_hash,
            )

        # 5. Stored hash matches recomputed SHA-256
        if stored_hash != recomputed_hash:
            return _fail(
                complaint_id=complaint_id,
                verified_at=verified_at,
                current_status=current_status,
                current_verification=current_verification,
                verified_events=len(verified_timeline),
                total_hashed=len(hashed_rows),
                legacy_count=legacy_count,
                has_legacy_boundary=has_legacy_boundary,
                events=verified_timeline,
                event_id=event_id,
                seq=seq,
                reason="Stored event hash does not match recomputed SHA-256 hash.",
                expected_prev_hash=expected_prev,
                stored_hash=stored_hash,
                recomputed_hash=recomputed_hash,
            )

        # Safe metadata extracted strictly through PUBLIC_METADATA_KEYS allowlist.
        safe_meta = sanitize_metadata(stored_payload.get("metadata"), row["event_type"])
        verified_timeline.append({
            "seq": seq,
            "eventId": event_id,
            "eventType": public_event_type(row["event_type"]),
            "storedEventType": row["event_type"],
            "actorRole": row["actor_type"],
            "roundNumber": row.get("round_number"),
            "reasonCode": row.get("reason_code"),
            "timestamp": row["created_at"],
            "previousHash": stored_prev,
            "hash": stored_hash,
            "metadata": safe_meta,
        })
        expected_prev = stored_hash
        expected_seq += 1

    has_legacy = legacy_count > 0 or has_legacy_boundary
    return {
        "complaintId": complaint_id,
        "verified": True,
        "chainStatus": "verified_from_boundary" if has_legacy else "verified",
        "hashAlgorithm": "SHA-256",
        "hashVersion": HASH_VERSION,
        "verifiedAt": verified_at,
        "status": current_status,
        "verification": current_verification,
        "verifiedEvents": len(verified_timeline),
        "totalEvents": len(hashed_rows),
        "legacyUnverifiedEvents": legacy_count,
        "legacyHistoryPresent": has_legacy,
        "legacyNotice": LEGACY_NOTICE_TEXT if has_legacy else None,
        "claim": RECEIPT_CLAIM_TEXT,
        "failure": None,
        "events": verified_timeline,
    }
