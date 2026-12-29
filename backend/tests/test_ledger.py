"""Hash-chained Resolution Receipt (Task 2): append-only lifecycle ledger, SHA-256 chain
verification, tamper detection, PII isolation, append-only triggers, transaction atomicity,
concurrency serialization, honest legacy boundary handling, and rate limiting."""

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import ledger
from app.lifecycle import RuleViolation
from app.ratelimit import InMemoryRateLimiter, RateLimitSettings, Rule
from app.store import ComplaintStore
from tests.test_cases_api import API, act, assign, move, report, respond
from tests.test_cases_api import api, make_api, org, staff  # noqa: F401
from tests.test_complaints import payload
from tests.test_evidence import JPEG
from tests.test_residents import bearer, resident_token


def upload_repair(api, headers, cid, content=JPEG):
    r = api.post(
        f"{API}/staff/complaints/{cid}/repair-evidence",
        files={"file": ("repair.jpg", content, "image/jpeg")},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["evidenceId"]


def _tamper_sqlite(db_path: str, sql: str, params=()):
    """Test helper: drop append-only triggers briefly to simulate out-of-band DB tampering."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TRIGGER IF EXISTS resolution_events_no_update")
        conn.execute("DROP TRIGGER IF EXISTS resolution_events_no_delete")
        conn.execute(sql, params)
        conn.commit()


def _full_lifecycle(api, staff, owner_headers=None):
    body = payload(description="Call Priya at 9876543210, priya@example.org — broken road")
    receipt = api.post(f"{API}/complaints", json=body, headers=owner_headers or {}).json()
    cid, claim = receipt["id"], receipt["claim"]
    orig_ev = api.post(
        f"{API}/complaints/{cid}/evidence",
        files={"file": ("orig.jpg", JPEG, "image/jpeg")},
        headers=bearer(receipt["uploadToken"]),
    ).json()["evidenceId"]
    assign(api, staff["ravi"], cid, dept="roads", assignee="asha")
    move(api, staff["asha"], cid, "In Progress", "Assigned", "Crew dispatched by Asha")
    repair_ev = upload_repair(api, staff["asha"], cid)
    move(api, staff["asha"], cid, "Marked Resolved", "In Progress", "Round 1 cold-mix patch by Asha")
    # Citizen disputes -> supervisor upholds (reopened) -> Round 2 -> confirm -> verified
    api.post(
        f"{API}/complaints/{cid}/citizen-responses",
        json={"claim": claim, "response": "Still Present", "reasonCode": "incorrect_repair", "note": "Priya checked; still open"},
    )
    act(api, staff["ravi"], f"/complaints/{cid}/dispute-decision",
        {"decision": "uphold", "reason": "Ravi inspected site", "expectedStatus": "Disputed"})
    repair_ev2 = upload_repair(api, staff["asha"], cid, JPEG + b"\x01\x02")
    move(api, staff["asha"], cid, "Marked Resolved", "Reopened", "Round 2 full resurfacing")
    respond(api, cid, claim, "Appears Resolved")
    return {"id": cid, "claim": claim, "orig_ev": orig_ev, "repair_ev": repair_ev, "repair_ev2": repair_ev2}


# ---------- Test 1: Normal lifecycle verification ----------

def test_1_normal_lifecycle_hash_chain_verifies(api, staff):
    info = _full_lifecycle(api, staff)
    r = api.get(f"{API}/complaints/{info['id']}/verify")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["complaintId"] == info["id"]
    assert v["verified"] is True
    assert v["chainStatus"] == "verified"
    assert v["hashAlgorithm"] == "SHA-256"
    assert v["verifiedEvents"] == v["totalEvents"]
    assert v["legacyHistoryPresent"] is False
    assert v["legacyUnverifiedEvents"] == 0
    assert v["failure"] is None
    assert v["claim"] == "This receipt verifies the recorded history has not been altered. It does not by itself prove the physical repair."

    types = [e["eventType"] for e in v["events"]]
    for required in ("submitted", "evidence_added", "assigned", "closure_claimed",
                     "citizen_disputed", "supervisor_decision", "citizen_confirmed", "verified"):
        assert required in types, f"missing required event type {required} in {types}"

    # Verify chain links independently in the test too.
    assert v["events"][0]["seq"] == 1
    assert v["events"][0]["previousHash"] is None
    for i in range(1, len(v["events"])):
        assert v["events"][i]["seq"] == i + 1
        assert v["events"][i]["previousHash"] == v["events"][i - 1]["hash"]

    # closure_claimed pins exact Task 1 repair evidence IDs (IDs only, no private URLs).
    claims = [e for e in v["events"] if e["eventType"] == "closure_claimed"]
    assert len(claims) == 2
    assert claims[0]["roundNumber"] == 1
    assert claims[0]["metadata"]["evidenceIds"] == [info["repair_ev"]]
    assert claims[1]["roundNumber"] == 2
    assert claims[1]["metadata"]["evidenceIds"] == [info["repair_ev"], info["repair_ev2"]]


# ---------- Test 2: Historical event content tampering ----------

@pytest.mark.sqlite_only
def test_2_historical_event_content_tampering_detected(api, staff, isolated_db_path):
    info = _full_lifecycle(api, staff)
    before = api.get(f"{API}/complaints/{info['id']}/verify").json()
    target = before["events"][2]  # mid-chain event

    _tamper_sqlite(isolated_db_path, "UPDATE resolution_events SET note = ? WHERE event_id = ?",
                   ("silently rewritten note", target["eventId"]))

    after = api.get(f"{API}/complaints/{info['id']}/verify").json()
    assert after["verified"] is False
    assert after["chainStatus"] == "tampered"
    assert after["failure"]["eventId"] == target["eventId"]
    assert after["failure"]["seq"] == target["seq"]
    assert after["verifiedEvents"] == target["seq"] - 1


# ---------- Test 3: Stored hash tampering ----------

@pytest.mark.sqlite_only
def test_3_stored_hash_tampering_detected(api, staff, isolated_db_path):
    info = _full_lifecycle(api, staff)
    before = api.get(f"{API}/complaints/{info['id']}/verify").json()
    target = before["events"][1]
    fake_hash = "0" * 64

    _tamper_sqlite(isolated_db_path, "UPDATE resolution_events SET event_hash = ? WHERE event_id = ?",
                   (fake_hash, target["eventId"]))

    after = api.get(f"{API}/complaints/{info['id']}/verify").json()
    assert after["verified"] is False
    assert after["chainStatus"] == "tampered"
    assert after["failure"]["eventId"] == target["eventId"]
    assert after["failure"]["seq"] == target["seq"]
    assert after["failure"]["storedHash"] == fake_hash
    assert after["failure"]["recomputedHash"] == target["hash"]
    assert after["verifiedEvents"] == target["seq"] - 1


# ---------- Test 4: Previous hash mismatch ----------

@pytest.mark.sqlite_only
def test_4_previous_hash_mismatch_detected(api, staff, isolated_db_path):
    info = _full_lifecycle(api, staff)
    before = api.get(f"{API}/complaints/{info['id']}/verify").json()
    target = before["events"][3]
    wrong_prev = "f" * 64

    _tamper_sqlite(isolated_db_path, "UPDATE resolution_events SET prev_hash = ? WHERE event_id = ?",
                   (wrong_prev, target["eventId"]))

    after = api.get(f"{API}/complaints/{info['id']}/verify").json()
    assert after["verified"] is False
    assert after["chainStatus"] == "tampered"
    assert after["failure"]["eventId"] == target["eventId"]
    assert after["failure"]["seq"] == target["seq"]
    assert after["failure"]["expectedPrevHash"] == before["events"][2]["hash"]
    assert after["verifiedEvents"] == target["seq"] - 1


# ---------- Test 5: Public endpoint privacy ----------

def test_5_public_verify_endpoint_contains_no_pii_or_private_data(api, staff):
    owner_token = resident_token(api, "priya.nair@example.org", "Priya Nair")
    info = _full_lifecycle(api, staff, owner_headers=bearer(owner_token))
    resp = api.get(f"{API}/complaints/{info['id']}/verify")
    assert resp.status_code == 200
    raw = json.dumps(resp.json()).lower()
    import re
    for secret in ("priya", "nair", "9876543210", "example.org", "13.100712", "77.596334",
                   "ravi", "meera", info["claim"].lower(), "storagekey", "supabase",
                   "http://", "https://", "cold-mix", "resurfacing", "priya checked"):
        assert secret not in raw, f"secret leaked in /verify response: {secret}"
    # Word-boundary check so JSON key "hashAlgorithm" doesn't false-match "asha".
    assert re.search(r"\basha\b", raw) is None, "staff username 'asha' leaked in /verify response"


# ---------- Test 6: Append-only protection ----------

@pytest.mark.sqlite_only
def test_6_append_only_triggers_block_update_and_delete(api, staff, isolated_db_path):
    info = _full_lifecycle(api, staff)
    with closing(sqlite3.connect(isolated_db_path)) as conn:
        for col, val in (("event_hash", "a" * 64), ("prev_hash", "b" * 64), ("payload_json", "{}"), ("note", "tampered")):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"UPDATE resolution_events SET {col} = ?", (val,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM resolution_events")


# ---------- Test 7: Transaction consistency ----------

def test_7_failed_lifecycle_transition_leaves_no_misleading_event(api, staff):
    receipt = report(api)
    cid = receipt["id"]
    assign(api, staff["ravi"], cid, dept="roads", assignee="asha")
    move(api, staff["asha"], cid, "In Progress", "Assigned", "Start work")
    before = api.get(f"{API}/complaints/{cid}/verify").json()

    # Attempt Marked Resolved WITHOUT repair evidence -> 409, no closure_claimed event left behind.
    fail = api.post(
        f"{API}/staff/complaints/{cid}/transitions",
        json={"to": "Marked Resolved", "expectedStatus": "In Progress", "explanation": "No photo"},
        headers=staff["asha"],
    )
    assert fail.status_code == 409
    after = api.get(f"{API}/complaints/{cid}/verify").json()
    assert after["verified"] is True
    assert after["totalEvents"] == before["totalEvents"]
    assert "closure_claimed" not in [e["eventType"] for e in after["events"]]


# ---------- Test 8: Concurrent lifecycle operations ----------

def test_8_concurrent_operations_produce_strictly_ordered_chain(isolated_db_path, org):
    store = ComplaintStore(isolated_db_path)
    store.initialize()
    record, _ = store.create(payload())
    cid = record["id"]
    ravi = store.get_staff("ravi")["pk"]
    asha = store.get_staff("asha")["pk"]
    store.assign(cid, ravi, "roads", "asha", "", "Submitted")
    store.transition(cid, asha, "In Progress", "Assigned", "Start")

    barrier = threading.Barrier(4)
    errors = []

    def add_photo(idx):
        barrier.wait()
        try:
            store.add_case_repair_evidence(cid, asha, {
                "evidenceId": f"ev_conc_{idx:018d}",
                "storageKey": f"{idx:032d}",
                "mediaType": "photo",
                "contentType": "image/jpeg",
                "byteSize": 100 + idx,
                "sha256": f"{idx:064x}",
                "capturedAt": None,
                "uploadedAt": "2026-12-29T03:30:00.000Z",
                "storageBackend": "local",
            })
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=add_photo, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    result = store.verify_complaint_chain(cid)
    assert result["verified"] is True
    assert result["chainStatus"] == "verified"
    seqs = [e["seq"] for e in result["events"]]
    assert seqs == list(range(1, len(seqs) + 1))
    assert sum(1 for e in result["events"] if e["eventType"] == "evidence_added") == 4
    store.close()


# ---------- Legacy pre-ledger complaint honest boundary handling ----------

@pytest.mark.sqlite_only
def test_legacy_unhashed_history_reported_honestly_and_boundary_chained(api, staff, isolated_db_path):
    receipt = report(api)
    cid = receipt["id"]
    # Simulate a pre-hash-chain database row by removing hash fields on the initial event.
    _tamper_sqlite(
        isolated_db_path,
        "UPDATE resolution_events SET seq = NULL, prev_hash = NULL, event_hash = NULL, hash_version = NULL, payload_json = NULL",
    )
    # Restore append-only triggers for subsequent normal writes.
    with closing(sqlite3.connect(isolated_db_path)) as conn:
        conn.execute("CREATE TRIGGER resolution_events_no_update BEFORE UPDATE ON resolution_events BEGIN SELECT RAISE(ABORT, 'resolution_events is append-only'); END")
        conn.execute("CREATE TRIGGER resolution_events_no_delete BEFORE DELETE ON resolution_events BEGIN SELECT RAISE(ABORT, 'resolution_events is append-only'); END")
        conn.commit()

    # Before any new event: must NOT claim verified=true! (report() wrote both submitted + evidence_added)
    legacy = api.get(f"{API}/complaints/{cid}/verify").json()
    assert legacy["verified"] is False
    assert legacy["chainStatus"] == "legacy_unhashed"
    assert legacy["legacyUnverifiedEvents"] == 2
    assert "not cryptographically verified" in legacy["legacyNotice"].lower()

    # Next lifecycle event inserts an honest legacy_history_boundary genesis event and chains from it.
    assign(api, staff["ravi"], cid, dept="roads", assignee="asha")
    after = api.get(f"{API}/complaints/{cid}/verify").json()
    assert after["verified"] is True
    assert after["chainStatus"] == "verified_from_boundary"
    assert after["legacyHistoryPresent"] is True
    assert after["legacyUnverifiedEvents"] == 2
    assert after["events"][0]["eventType"] == "legacy_history_boundary"
    assert after["events"][1]["eventType"] == "assigned"
    assert after["events"][1]["previousHash"] == after["events"][0]["hash"]


# ---------- Rate limiting & 404 handling ----------

def test_verify_endpoint_rate_limited_and_404_on_unknown(make_api, org):
    settings = replace(RateLimitSettings(), verify_per_complaint=Rule(2, 60), verify_per_ip=Rule(20, 60))
    client = make_api(rate_limit_settings=settings, rate_limiter=InMemoryRateLimiter())
    assert client.get(f"{API}/complaints/not-an-id/verify").status_code == 404
    assert client.get(f"{API}/complaints/NCL-2026-ZZZZZZ/verify").status_code == 404
    cid = TestClient(client.app, client=("10.0.2.1", 5000)).post(f"{API}/complaints", json=payload()).json()["id"]
    codes = [TestClient(client.app, client=(f"10.0.2.{i + 2}", 5000)).get(f"{API}/complaints/{cid}/verify").status_code for i in range(3)]
    assert codes == [200, 200, 429]

