"""Proof-loop core (Task 1): repair-evidence closure gate, immutable resolution rounds,
reason-coded citizen disputes reopening contested cases, conflict-of-interest enforcement,
silence-based provisional closure, state-transition integrity, concurrency/idempotency,
and API security checks."""

import json
import sqlite3
import threading
from contextlib import closing

import pytest

from app import lifecycle as lc
from app.lifecycle import RuleViolation
from app.store import ComplaintStore
from tests.test_cases_api import API, act, assign, move, public, report, respond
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


def start_in_progress(api, staff, cid):
    assign(api, staff["ravi"], cid, dept="roads", assignee="asha")
    return move(api, staff["asha"], cid, "In Progress", "Assigned", "Crew dispatched.")


def close_round(api, staff, cid, actor_key="asha", explanation="Repair completed on site."):
    ev_id = upload_repair(api, staff[actor_key], cid)
    current = api.get(f"{API}/staff/complaints/{cid}", headers=staff[actor_key]).json()["status"]
    case = move(api, staff[actor_key], cid, "Marked Resolved", current, explanation)
    return case, ev_id


# ---------- Task 1A: Evidence gate on closure ----------

@pytest.mark.parametrize("actor_key", ["asha", "ravi", "meera"])
def test_closure_rejected_without_repair_evidence_even_with_original_photo(api, staff, actor_key):
    receipt = report(api, shareEvidence=True)  # original complaint photo IS uploaded
    cid = receipt["id"]
    start_in_progress(api, staff, cid)

    r = api.post(
        f"{API}/staff/complaints/{cid}/transitions",
        json={"to": "Marked Resolved", "expectedStatus": "In Progress", "explanation": "Tried without repair photo"},
        headers=staff[actor_key],
    )
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "repair_evidence_required"
    assert err["message"] == "Repair evidence is required before marking resolved."
    assert public(api, cid)["status"] == "In Progress"


def test_closure_accepted_with_repair_evidence_records_immutable_round_and_freezes_evidence(api, staff):
    receipt = report(api)
    cid = receipt["id"]
    start_in_progress(api, staff, cid)

    ev1 = upload_repair(api, staff["asha"], cid)
    case = move(api, staff["asha"], cid, "Marked Resolved", "In Progress", "Patched pothole with cold mix.")
    assert case["status"] == "Marked Resolved"
    assert case["verification"] == "Pending Verification"
    assert case["witnessSummary"]["repairEvidence"] == "submitted_unverified"
    assert case["witnessSummary"]["citizenConfirmation"] == "pending"
    assert case["witnessSummary"]["neighbourhoodVerification"] == "not_implemented"
    assert case["witnessSummary"]["threeWitnessVerified"] is False
    assert case["witnessSummary"]["label"] == "Marked resolved (claimed, awaiting verification)"

    rounds = case["resolutionRounds"]
    assert len(rounds) == 1
    assert rounds[0]["roundNumber"] == 1
    assert rounds[0]["claimedBy"]["username"] == "asha"
    assert rounds[0]["evidenceIds"] == [ev1]
    assert rounds[0]["outcome"] == "awaiting_verification"
    assert [e["eventType"] for e in rounds[0]["events"]] == ["closure_claimed"]

    # Uploading a second repair photo later must NOT silently alter Round 1's frozen evidence references.
    ev2 = upload_repair(api, staff["asha"], cid, JPEG + b"\x00\x00")
    after = api.get(f"{API}/staff/complaints/{cid}", headers=staff["asha"]).json()
    assert after["resolutionRounds"][0]["evidenceIds"] == [ev1]
    assert {e["evidenceId"] for e in after["repairEvidence"]} == {ev1, ev2}


# ---------- Task 1B: Citizen dispute reopens & preserves history ----------

@pytest.mark.parametrize("reason_code", list(lc.DISPUTE_REASON_CODES))
def test_citizen_dispute_with_each_reason_code_moves_out_of_marked_resolved(api, staff, reason_code):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    r = api.post(
        f"{API}/complaints/{cid}/citizen-responses",
        json={"claim": claim, "response": "Still Present", "reasonCode": reason_code, "note": "Verified on site"},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out == {
        "verification": "Disputed",
        "status": "Disputed",
        "changed": True,
        "roundNumber": 1,
        "disputeReasonCode": reason_code,
    }
    pub = public(api, cid)
    assert pub["status"] == "Disputed"
    assert pub["verification"] == "Disputed"
    assert pub["witnessSummary"]["closureState"] == "disputed"
    assert pub["witnessSummary"]["citizenConfirmation"] == "disputed"
    assert pub["publicEvidence"] == [], "disputed closure hides public repair evidence"
    assert pub["resolutionRounds"][0]["disputeReasonCode"] == reason_code
    assert pub["resolutionRounds"][0]["disputedAt"] is not None


def test_dispute_invalid_reason_code_rejected(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    r = api.post(f"{API}/complaints/{cid}/citizen-responses", json={"claim": claim, "response": "Still Present", "reasonCode": "bad_reason"})
    assert r.status_code == 422
    r2 = api.post(f"{API}/complaints/{cid}/citizen-responses", json={"claim": claim, "response": "Appears Resolved", "reasonCode": "still_unresolved"})
    assert r2.status_code == 422 and r2.json()["error"]["code"] == "invalid_reason_code"


def test_round2_closure_preserves_round1_dispute_and_evidence(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    _, ev1 = close_round(api, staff, cid, actor_key="asha", explanation="Round 1 patch")

    respond(api, cid, claim, "Still Present", expect=200)
    # Officer who claimed closure cannot decide their own dispute (tested below); supervisor Ravi upholds it.
    upheld = act(api, staff["ravi"], f"/complaints/{cid}/dispute-decision",
                 {"decision": "uphold", "reason": "Pothole remains open", "expectedStatus": "Disputed"})
    assert upheld["status"] == "Reopened" and upheld["verification"] == "Reinspection Required"

    ev2 = upload_repair(api, staff["asha"], cid)
    round2 = move(api, staff["asha"], cid, "Marked Resolved", "Reopened", "Round 2 full resurfacing")
    assert round2["status"] == "Marked Resolved" and round2["verification"] == "Pending Verification"
    assert len(round2["resolutionRounds"]) == 2

    r1, r2 = round2["resolutionRounds"]
    assert r1["roundNumber"] == 1
    assert r1["evidenceIds"] == [ev1]
    assert r1["disputeReasonCode"] == "still_unresolved"
    assert r1["disputedAt"] is not None
    assert r1["supervisorDecision"] == "uphold"
    assert r1["supervisorDecidedBy"]["username"] == "ravi"
    assert r2["roundNumber"] == 2
    assert r2["evidenceIds"] == [ev1, ev2]
    assert r2["outcome"] == "awaiting_verification"


def test_claimant_cannot_decide_their_own_contested_closure(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    # Supervisor Ravi claims closure themselves.
    close_round(api, staff, cid, actor_key="ravi", explanation="Supervisor claimed closure")

    api.post(f"{API}/complaints/{cid}/citizen-responses",
             json={"claim": claim, "response": "Still Present", "reasonCode": "incorrect_repair"})

    # Ravi tries to reject or uphold their own disputed closure -> 403 self_review_forbidden.
    for decision in ("reject", "uphold"):
        refused = act(api, staff["ravi"], f"/complaints/{cid}/dispute-decision",
                      {"decision": decision, "reason": "I say it is fine", "expectedStatus": "Disputed"}, expect=403)
        assert refused["error"]["code"] == "self_review_forbidden"

    # Ravi's allowedActions must not offer decide_dispute.
    ravi_actions = {a["action"] for a in api.get(f"{API}/staff/complaints/{cid}", headers=staff["ravi"]).json()["allowedActions"]}
    assert "decide_dispute" not in ravi_actions

    # Another supervisor/admin (Meera) CAN decide the dispute.
    meera_actions = {a["action"] for a in api.get(f"{API}/staff/complaints/{cid}", headers=staff["meera"]).json()["allowedActions"]}
    assert "decide_dispute" in meera_actions
    rejected = act(api, staff["meera"], f"/complaints/{cid}/dispute-decision",
                   {"decision": "reject", "reason": "Independent inspection verified patch holds", "expectedStatus": "Disputed"})
    assert rejected["status"] == "Marked Resolved", "rejecting a dispute returns to awaiting verification, not Verified Resolved"
    assert rejected["verification"] == "Pending Verification"
    r1 = rejected["resolutionRounds"][0]
    assert r1["disputeReasonCode"] == "incorrect_repair", "rejected dispute is preserved"
    assert r1["supervisorDecision"] == "reject"
    # Supervisor decision must never be recorded as a neighbourhood witness confirmation.
    assert r1["neighbourhoodConfirmations"] == 0
    assert {e["actorType"] for e in r1["events"] if e["eventType"] == "dispute_rejected"} == {"staff"}


def test_disputed_case_visible_in_supervisor_contested_queue_and_dashboard(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)
    api.post(f"{API}/complaints/{cid}/citizen-responses",
             json={"claim": claim, "response": "Still Present", "reasonCode": "wrong_location"})

    contested = api.get(f"{API}/staff/supervisor/complaints?contested=true", headers=staff["meera"]).json()
    assert [i["id"] for i in contested["items"]] == [cid]
    assert contested["items"][0]["status"] == "Disputed"

    dash = api.get(f"{API}/staff/supervisor/dashboard", headers=staff["meera"]).json()
    assert dash["totals"]["open"] == 1 and dash["totals"]["resolved"] == 0
    assert dash["closureSummary"]["disputed"] == 1


# ---------- Task 1C: Distinct states, silence = UNCONFIRMED, privacy ----------

def test_silence_provisional_closure_stays_unconfirmed_and_challengeable(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    # Cannot Confirm never resolves or rejects.
    cc = respond(api, cid, claim, "Cannot Confirm")
    assert cc["changed"] is False and cc["status"] == "Marked Resolved" and cc["verification"] == "Pending Verification"

    # Official cannot provisionally close.
    act(api, staff["asha"], f"/complaints/{cid}/provisional-close",
        {"reason": "7 days elapsed", "expectedStatus": "Marked Resolved"}, expect=403)

    # Supervisor triggers provisional closure on silence.
    prov = act(api, staff["ravi"], f"/complaints/{cid}/provisional-close",
               {"reason": "No citizen response after 7-day window", "expectedStatus": "Marked Resolved"})
    assert prov["status"] == "Provisionally Closed-Unverified"
    assert prov["verification"] == "Unconfirmed"
    assert prov["witnessSummary"]["closureState"] == "provisionally_closed_unverified"
    assert prov["witnessSummary"]["citizenConfirmation"] == "unconfirmed"
    assert prov["witnessSummary"]["threeWitnessVerified"] is False
    assert "unverified" in prov["witnessSummary"]["label"].lower()

    dash = api.get(f"{API}/staff/supervisor/dashboard", headers=staff["meera"]).json()
    assert dash["totals"]["resolved"] == 0
    assert dash["closureSummary"]["verifiedResolved"] == 0
    assert dash["closureSummary"]["provisionallyClosedUnverified"] == 1

    # Provisionally closed-unverified remains challengeable by citizen.
    dispute = api.post(f"{API}/complaints/{cid}/citizen-responses",
                       json={"claim": claim, "response": "Still Present", "reasonCode": "issue_returned"}).json()
    assert dispute["status"] == "Disputed" and dispute["verification"] == "Disputed"


def test_cannot_provisionally_close_disputed_or_confirmed_case(api, staff):
    r1 = report(api)
    start_in_progress(api, staff, r1["id"])
    close_round(api, staff, r1["id"])
    respond(api, r1["id"], r1["claim"], "Still Present")
    act(api, staff["ravi"], f"/complaints/{r1['id']}/provisional-close",
        {"reason": "Try anyway", "expectedStatus": "Disputed"}, expect=409)

    r2 = report(api)
    start_in_progress(api, staff, r2["id"])
    close_round(api, staff, r2["id"])
    respond(api, r2["id"], r2["claim"], "Appears Resolved")
    act(api, staff["ravi"], f"/complaints/{r2['id']}/provisional-close",
        {"reason": "Try anyway", "expectedStatus": "Verified Resolved"}, expect=409)


def test_verified_resolved_can_still_be_disputed_if_issue_returns(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    confirmed = respond(api, cid, claim, "Appears Resolved")
    assert confirmed["status"] == "Verified Resolved" and confirmed["verification"] == "Citizen Confirmed"

    # Issue returns -> moves OUT of Verified Resolved into Disputed, preserving prior confirmation event.
    dispute = api.post(f"{API}/complaints/{cid}/citizen-responses",
                       json={"claim": claim, "response": "Still Present", "reasonCode": "issue_returned"}).json()
    assert dispute["status"] == "Disputed" and dispute["verification"] == "Disputed"
    events = [e["eventType"] for e in api.get(f"{API}/staff/complaints/{cid}", headers=staff["ravi"]).json()["resolutionRounds"][0]["events"]]
    assert events == ["closure_claimed", "citizen_confirmed", "verified", "citizen_disputed"]


def test_level_2_round_waits_for_additional_witnesses_on_complainant_confirmation():
    c = {"status": "Marked Resolved", "verification": "Pending Verification", "departmentPk": 10}
    new_status, new_verification, _ = lc.citizen_verification(c, "Appears Resolved", verification_level=2, has_repair_evidence=True)
    assert new_status is None and new_verification == "Citizen Confirmed"
    summary = lc.witness_summary(c | {"verification": "Citizen Confirmed"}, verification_level=2, has_repair_evidence=True)
    assert summary["threeWitnessVerified"] is False
    assert summary["neighbourhoodVerification"] == "not_implemented"


# ---------- State-transition integrity & API security ----------

def test_direct_transitions_to_verification_controlled_states_and_out_of_disputed_rejected(api, staff):
    receipt = report(api)
    cid, claim = receipt["id"], receipt["claim"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    for target in ("Verified Resolved", "Disputed", "Provisionally Closed-Unverified"):
        for who in ("asha", "ravi", "meera"):
            r = api.post(
                f"{API}/staff/complaints/{cid}/transitions",
                json={"to": target, "expectedStatus": "Marked Resolved", "explanation": "Bypass attempt"},
                headers=staff[who],
            )
            assert r.status_code == 409, (who, target, r.text)

    respond(api, cid, claim, "Still Present")
    for who in ("asha", "ravi", "meera"):
        r = api.post(
            f"{API}/staff/complaints/{cid}/transitions",
            json={"to": "Marked Resolved", "expectedStatus": "Disputed", "explanation": "Bypass dispute"},
            headers=staff[who],
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "dispute_decision_required"


def test_citizens_can_only_dispute_their_own_or_claim_code_complaints(api, staff):
    owner_token = resident_token(api, "owner@example.org", "Owner")
    other_token = resident_token(api, "other@example.org", "Other")
    r = api.post(f"{API}/complaints", json=payload(description="Private owner report"), headers=bearer(owner_token))
    receipt = r.json()
    cid = receipt["id"]
    api.post(f"{API}/complaints/{cid}/evidence", files={"file": ("e.jpg", JPEG, "image/jpeg")},
             headers=bearer(receipt["uploadToken"]))
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    # Wrong claim code -> 401
    respond(api, cid, "wrong-claim-code", "Still Present", expect=401)
    # Different resident trying to dispute -> 404
    bad_res = api.post(
        f"{API}/residents/me/complaints/{cid}/citizen-responses",
        json={"response": "Still Present", "reasonCode": "still_unresolved"},
        headers=bearer(other_token),
    )
    assert bad_res.status_code == 404
    # Unauthenticated -> 401
    assert api.post(f"{API}/residents/me/complaints/{cid}/citizen-responses",
                    json={"response": "Still Present", "reasonCode": "still_unresolved"}).status_code == 401
    # Owning resident -> 200 and moves case out of Marked Resolved
    ok = api.post(
        f"{API}/residents/me/complaints/{cid}/citizen-responses",
        json={"response": "Still Present", "reasonCode": "insufficient_evidence", "note": "Photo too blurry"},
        headers=bearer(owner_token),
    )
    assert ok.status_code == 200 and ok.json()["status"] == "Disputed"


def test_claim_token_dispute_cross_complaint_rejection_and_per_complaint_rate_limit(api, staff, make_api, org):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from app.ratelimit import InMemoryRateLimiter, RateLimitSettings, Rule

    # Two separate anonymous (no-account) complaints with their own claim tokens.
    r_a = report(api)
    r_b = report(api)
    start_in_progress(api, staff, r_a["id"])
    close_round(api, staff, r_a["id"])
    start_in_progress(api, staff, r_b["id"])
    close_round(api, staff, r_b["id"])

    # Wrong token on A -> 401, identical message to unknown valid-format ID; A stays Marked Resolved.
    wrong = respond(api, r_a["id"], "not-the-right-claim-code", "Still Present", expect=401)
    unknown = respond(api, "NCL-2026-ZZZZZZ", r_a["claim"], "Still Present", expect=401)
    assert wrong["error"]["message"] == unknown["error"]["message"]
    assert public(api, r_a["id"])["status"] == "Marked Resolved"

    # A's valid claim token cannot dispute complaint B.
    cross = api.post(
        f"{API}/complaints/{r_b['id']}/citizen-responses",
        json={"claim": r_a["claim"], "response": "Still Present", "reasonCode": "incorrect_repair"},
    )
    assert cross.status_code == 401
    assert cross.json()["error"]["message"] == wrong["error"]["message"]
    assert public(api, r_b["id"])["status"] == "Marked Resolved"

    # A's own claim token disputes A, appends event, and exposes supervisor decision + reason publicly.
    ok = api.post(
        f"{API}/complaints/{r_a['id']}/citizen-responses",
        json={"claim": r_a["claim"], "response": "Still Present", "reasonCode": "incorrect_repair", "note": "Patch washed out"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "Disputed" and ok.json()["verification"] == "Disputed"
    act(api, staff["ravi"], f"/complaints/{r_a['id']}/dispute-decision",
        {"decision": "uphold", "reason": "Confirmed still open on site", "expectedStatus": "Disputed"})
    pub = public(api, r_a["id"])
    assert pub["resolutionRounds"][0]["supervisorDecision"] == "uphold"
    assert pub["resolutionRounds"][0]["supervisorReason"] == "Confirmed still open on site"
    assert pub["resolutionRounds"][0]["decidedAt"] is not None

    # Rate limit per complaint applies even when attempts come from different client IPs.
    settings = replace(RateLimitSettings(), citizen_response_per_complaint=Rule(2, 3600), citizen_response_per_ip=Rule(20, 900))
    limited = make_api(rate_limit_settings=settings, rate_limiter=InMemoryRateLimiter())
    cid = TestClient(limited.app, client=("10.0.1.1", 5000)).post(f"{API}/complaints", json=payload()).json()["id"]
    statuses = [
        TestClient(limited.app, client=(f"10.0.1.{i + 2}", 5000)).post(
            f"{API}/complaints/{cid}/citizen-responses",
            json={"claim": "wrong", "response": "Still Present", "reasonCode": "still_unresolved"},
        ).status_code
        for i in range(3)
    ]
    assert statuses == [401, 401, 429]


def test_resident_account_dispute_still_works(api, staff):
    token = resident_token(api, "citizen.dispute@example.org", "Citizen")
    receipt = api.post(f"{API}/complaints", json=payload(description="Needs fix"), headers=bearer(token)).json()
    cid = receipt["id"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    res = api.post(
        f"{API}/residents/me/complaints/{cid}/citizen-responses",
        json={"response": "Still Present", "reasonCode": "issue_returned", "note": "Returned after rain"},
        headers=bearer(token),
    )
    assert res.status_code == 200
    assert res.json() == {
        "verification": "Disputed",
        "status": "Disputed",
        "changed": True,
        "roundNumber": 1,
        "disputeReasonCode": "issue_returned",
    }
    assert public(api, cid)["status"] == "Disputed"


def test_staff_cannot_upload_repair_evidence_to_unauthorised_complaint(api, staff):
    cid = report(api)["id"]
    assign(api, staff["ravi"], cid, dept="roads")
    url = f"{API}/staff/complaints/{cid}/repair-evidence"
    assert api.post(url, files={"file": ("r.jpg", JPEG, "image/jpeg")}, headers=staff["bilal"]).status_code == 403
    assert api.post(url, files={"file": ("r.jpg", JPEG, "image/jpeg")}).status_code == 401


def test_public_payloads_contain_no_pii_exact_gps_or_original_photos(api, staff):
    owner_token = resident_token(api, "priya.nair@example.org", "Priya Nair")
    body = payload(description="Call me at 9876543210 — Priya Nair", shareEvidence=True)
    receipt = api.post(f"{API}/complaints", json=body, headers=bearer(owner_token)).json()
    cid = receipt["id"]
    orig_up = api.post(f"{API}/complaints/{cid}/evidence", files={"file": ("orig.jpg", JPEG, "image/jpeg")},
                       headers=bearer(receipt["uploadToken"])).json()
    start_in_progress(api, staff, cid)
    repair_id = upload_repair(api, staff["asha"], cid)
    move(api, staff["asha"], cid, "Marked Resolved", "In Progress", "Repaired.")

    pub_detail = api.get(f"{API}/complaints/{cid}").json()
    pub_list = api.get(f"{API}/complaints").json()
    # Original evidence photo is never returned even with shareEvidence=True.
    assert api.get(f"{API}/complaints/{cid}/public-evidence/{orig_up['evidenceId']}").status_code == 404
    assert [e["evidenceId"] for e in pub_detail["publicEvidence"]] == [repair_id]

    for blob in (json.dumps(pub_detail), json.dumps(pub_list)):
        for secret in ("priya", "9876543210", "example.org", "13.100712", "77.596334", "asha", "ravi",
                       receipt["claim"], orig_up["evidenceId"], "storageKey", "supabase"):
            assert secret.lower() not in blob.lower(), secret


# ---------- Concurrency, idempotency & append-only triggers ----------

def test_concurrent_closure_claims_create_exactly_one_round(isolated_db_path, org):
    store = ComplaintStore(isolated_db_path)
    store.initialize()
    record, _ = store.create(payload())
    cid = record["id"]
    ravi = store.get_staff("ravi")["pk"]
    asha = store.get_staff("asha")["pk"]
    store.assign(cid, ravi, "roads", "asha", "", "Submitted")
    store.transition(cid, asha, "In Progress", "Assigned", "Start")
    store.add_case_repair_evidence(cid, asha, {
        "evidenceId": "ev_" + "r" * 22, "storageKey": "a" * 32, "mediaType": "photo",
        "contentType": "image/jpeg", "byteSize": 100, "sha256": "f" * 64,
        "capturedAt": None, "uploadedAt": "2026-10-30T10:00:00.000Z", "storageBackend": "local",
    })

    results, barrier = [], threading.Barrier(4)

    def close_attempt():
        barrier.wait()
        try:
            store.transition(cid, asha, "Marked Resolved", "In Progress", "Done")
            results.append("ok")
        except RuleViolation as exc:
            results.append(exc.status)

    threads = [threading.Thread(target=close_attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results, key=str) == [409, 409, 409, "ok"]
    detail = store.case_detail(cid, ravi)
    assert len(detail["resolutionRounds"]) == 1
    store.close()


def test_concurrent_disputes_do_not_overwrite_first_dispute_record(isolated_db_path, org):
    store = ComplaintStore(isolated_db_path)
    store.initialize()
    record, _ = store.create(payload())
    cid = record["id"]
    ravi = store.get_staff("ravi")["pk"]
    asha = store.get_staff("asha")["pk"]
    store.assign(cid, ravi, "roads", "asha", "", "Submitted")
    store.transition(cid, asha, "In Progress", "Assigned", "Start")
    store.add_case_repair_evidence(cid, asha, {
        "evidenceId": "ev_" + "s" * 22, "storageKey": "b" * 32, "mediaType": "photo",
        "contentType": "image/jpeg", "byteSize": 100, "sha256": "e" * 64,
        "capturedAt": None, "uploadedAt": "2026-10-30T10:00:00.000Z", "storageBackend": "local",
    })
    store.transition(cid, asha, "Marked Resolved", "In Progress", "Done")

    outcomes, barrier = [], threading.Barrier(2)

    def dispute_attempt(code):
        barrier.wait()
        res = store.citizen_response(cid, "Still Present", reason_code=code)
        outcomes.append((res["changed"], res["status"], res["disputeReasonCode"]))

    t1 = threading.Thread(target=dispute_attempt, args=("incorrect_repair",))
    t2 = threading.Thread(target=dispute_attempt, args=("wrong_location",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert sum(1 for changed, _, _ in outcomes if changed) == 1
    assert all(status == "Disputed" for _, status, _ in outcomes)
    winning_reason = next(code for changed, _, code in outcomes if changed)
    detail = store.case_detail(cid, ravi)
    dispute_events = [e for e in detail["resolutionRounds"][0]["events"] if e["eventType"] == "citizen_disputed"]
    assert len(dispute_events) == 1
    assert dispute_events[0]["reasonCode"] == winning_reason
    store.close()


@pytest.mark.sqlite_only
def test_resolution_tables_are_append_only_at_db_level_and_no_delete_api(api, staff, isolated_db_path):
    receipt = report(api)
    cid = receipt["id"]
    start_in_progress(api, staff, cid)
    close_round(api, staff, cid)

    with closing(sqlite3.connect(isolated_db_path)) as conn:
        for table, col, val in (
            ("resolution_rounds", "claim_explanation", "tampered"),
            ("resolution_round_evidence", "role", "original"),
            ("resolution_events", "note", "tampered"),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"UPDATE {table} SET {col} = ?", (val,))
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"DELETE FROM {table}")

    # No HTTP delete/put/patch path edits or removes history.
    assert api.delete(f"{API}/staff/complaints/{cid}", headers=staff["meera"]).status_code in (404, 405)
    assert api.put(f"{API}/staff/complaints/{cid}", json={}, headers=staff["meera"]).status_code in (404, 405)
    assert api.patch(f"{API}/staff/complaints/{cid}", json={}, headers=staff["meera"]).status_code in (404, 405)
