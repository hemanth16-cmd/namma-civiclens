"""Task 3 — Evidence Integrity Score tests:
cross-complaint reuse, identical before/after, chronology violations, missing GPS/EXIF weight
renormalisation, exact score arithmetic, outcome precedence, citizen/public privacy, immutable
assessment history, Task 2 hash-chain integration, supervisor acknowledgement enforcement,
and honest video evidence handling."""

import io
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app import evidence_integrity as ei
from tests.test_cases_api import API, act, assign, move, public, report, respond
from tests.test_cases_api import api, make_api, org, staff  # noqa: F401
from tests.test_complaints import payload
from tests.test_residents import bearer, resident_token


def _make_scene_jpeg(variant: str = "before", size: tuple[int, int] = (480, 360)) -> bytes:
    """Create a realistic, sharp, well-lit synthetic JPEG photograph for deterministic tests."""
    img = Image.new("RGB", size, (130, 138, 145))
    draw = ImageDraw.Draw(img)
    # Road grid / curb structure shared across before/after so scene similarity is high.
    for x in range(0, size[0], 40):
        draw.line([(x, 0), (x, size[1])], fill=(95, 102, 110), width=2)
    for y in range(0, size[1], 40):
        draw.line([(0, y), (size[0], y)], fill=(165, 170, 176), width=2)
    draw.rectangle([(40, 60), (size[0] - 40, 110)], fill=(70, 90, 120))
    draw.rectangle([(40, 260), (size[0] - 40, 310)], fill=(185, 175, 155))
    if variant == "before":
        draw.ellipse([(170, 130), (310, 240)], fill=(35, 30, 28), outline=(220, 210, 190), width=4)
        draw.polygon([(195, 150), (260, 140), (295, 200), (220, 225)], fill=(18, 18, 22))
    elif variant == "after":
        # Same scene/background, dark patched pothole area replaced with fresh asphalt texture.
        draw.rectangle([(155, 125), (325, 245)], fill=(108, 112, 118), outline=(142, 146, 150), width=3)
        for dx in range(165, 320, 18):
            draw.line([(dx, 130), (dx, 240)], fill=(96, 100, 106), width=2)
        for dy in range(135, 240, 18):
            draw.line([(160, dy), (320, dy)], fill=(122, 126, 132), width=1)
    elif variant == "different":
        # Completely different scene (high-contrast bright sky/diagonal stripes).
        img = Image.new("RGB", size, (235, 240, 180))
        d2 = ImageDraw.Draw(img)
        for x in range(0, size[0], 16):
            d2.rectangle([(x, 0), (x + 8, size[1])], fill=(20, 140, 220))
    elif variant == "blurry":
        img = Image.new("RGB", size, (128, 128, 128))  # zero variance -> Laplacian variance 0
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _create_with_photo(api, staff, img_bytes, *, headers=None, gps_override=None):
    body = payload()
    if gps_override:
        body["gps"].update(gps_override)
    receipt = api.post(f"{API}/complaints", json=body, headers=headers or {}).json()
    cid = receipt["id"]
    ev = api.post(
        f"{API}/complaints/{cid}/evidence",
        files={"file": ("orig.jpg", img_bytes, "image/jpeg")},
        headers=bearer(receipt["uploadToken"]),
    )
    assert ev.status_code == 201, ev.text
    assign(api, staff["ravi"], cid, dept="roads", assignee="asha")
    move(api, staff["asha"], cid, "In Progress", "Assigned", "Crew dispatched")
    return receipt


def _upload_repair(api, headers, cid, img_bytes, *, lat=None, lng=None, captured_at=None):
    data = {}
    if lat is not None and lng is not None:
        data["lat"] = str(lat)
        data["lng"] = str(lng)
        data["sourceType"] = "gps"
    if captured_at is not None:
        data["capturedAt"] = captured_at
    r = api.post(
        f"{API}/staff/complaints/{cid}/repair-evidence",
        files={"file": ("repair.jpg", img_bytes, "image/jpeg")},
        data=data,
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["evidenceId"]


# ---------- TEST 1: Cross-complaint image reuse ----------

def test_1_cross_complaint_image_reuse_flagged_not_rejected(api, staff):
    before_a = _make_scene_jpeg("before")
    repair_shared = _make_scene_jpeg("after")
    rec_a = _create_with_photo(api, staff, before_a)
    rec_b = _create_with_photo(api, staff, _make_scene_jpeg("different"))

    ev_a = _upload_repair(api, staff["asha"], rec_a["id"], repair_shared, lat=13.1007, lng=77.5963)
    # Same image uploaded to Complaint B -> accepted (NOT auto-rejected), flagged for human inspection.
    ev_b = _upload_repair(api, staff["asha"], rec_b["id"], repair_shared, lat=13.1007, lng=77.5963)
    assert ev_b.startswith("ev_")

    report_b = api.get(f"{API}/staff/complaints/{rec_b['id']}/integrity", headers=staff["ravi"]).json()
    latest = report_b["assessments"][0]
    assert latest["outcome"] == "flagged_for_human_inspection"
    assert latest["hasInspectionFlag"] is True
    reuse_check = next(c for c in latest["checks"] if c["id"] == "image_reuse")
    assert reuse_check["status"] == "fail"
    assert reuse_check["measurement"]["matches"][0]["complaintId"] == rec_a["id"]
    assert reuse_check["measurement"]["matches"][0]["evidenceId"] == ev_a


# ---------- TEST 2: Identical before/after image ----------

def test_2_identical_before_after_image_flagged(api, staff):
    same = _make_scene_jpeg("before")
    rec = _create_with_photo(api, staff, same)
    _upload_repair(api, staff["asha"], rec["id"], same, lat=13.1007, lng=77.5963)

    rep = api.get(f"{API}/staff/complaints/{rec['id']}/integrity", headers=staff["ravi"]).json()
    latest = rep["assessments"][0]
    assert latest["outcome"] == "flagged_for_human_inspection"
    scene = next(c for c in latest["checks"] if c["id"] == "scene_similarity")
    assert scene["status"] == "warning"
    assert scene["failureReason"] == "identical_before_after"


# ---------- TEST 3: Chronology violation ----------

def test_3_chronology_violation_predates_complaint(api, staff):
    rec = _create_with_photo(api, staff, _make_scene_jpeg("before"))
    old_ts = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat().replace("+00:00", "Z")
    _upload_repair(api, staff["asha"], rec["id"], _make_scene_jpeg("after"), lat=13.1007, lng=77.5963, captured_at=old_ts)

    rep = api.get(f"{API}/staff/complaints/{rec['id']}/integrity", headers=staff["ravi"]).json()
    latest = rep["assessments"][0]
    chrono = next(c for c in latest["checks"] if c["id"] == "chronology")
    assert chrono["status"] == "fail"
    assert chrono["failureReason"] == "predates_complaint"
    assert "predates complaint submission" in chrono["explanation"].lower()
    assert latest["outcome"] in ("request_better_evidence", "flagged_for_human_inspection")


# ---------- TEST 4: Missing GPS and EXIF ----------

def test_4_missing_gps_and_exif_renormalise_weights_to_100(api, staff):
    rec = _create_with_photo(api, staff, _make_scene_jpeg("before"))
    _upload_repair(api, staff["asha"], rec["id"], _make_scene_jpeg("after"))  # no GPS, no capturedAt

    rep = api.get(f"{API}/staff/complaints/{rec['id']}/integrity", headers=staff["ravi"]).json()
    latest = rep["assessments"][0]
    loc = next(c for c in latest["checks"] if c["id"] == "location_proximity")
    chrono = next(c for c in latest["checks"] if c["id"] == "chronology")
    assert loc["availability"] == "not_available" and loc["status"] == "not_available"
    assert loc["score"] is None and loc["effectiveWeight"] == 0.0
    assert chrono["availability"] == "not_available" and chrono["status"] == "not_available"
    assert chrono["score"] is None and chrono["effectiveWeight"] == 0.0

    avail = [c for c in latest["checks"] if c["availability"] == "available"]
    assert len(avail) == 3
    assert round(sum(c["effectiveWeight"] for c in avail), 2) == 100.0
    expected_score = round(sum(c["weightedContribution"] for c in avail), 2)
    assert abs(latest["overallScore"] - expected_score) <= 0.01


# ---------- TEST 5: Score arithmetic ----------

def test_5_score_arithmetic_and_renormalisation_exact():
    checks = [
        ei._mk_check("location_proximity", "pass", 100.0, None, "ok"),
        ei._mk_check("scene_similarity", "pass", 80.0, None, "ok"),
        ei._mk_check("image_reuse", "pass", 100.0, None, "ok"),
        ei._mk_check("chronology", "not_available", None, None, "missing"),
        ei._mk_check("quality_completeness", "pass", 60.0, None, "ok"),
    ]
    overall, outcome, flags = ei.compute_scores_and_outcome(checks)
    assert outcome == "passes_preliminary_checks" and flags == []
    # Available original weights: 25 + 25 + 20 + 15 = 85
    # Effective weights: 29.41, 29.41, 23.53, 17.65 (sum = 100.00)
    eff_sum = sum(c["effectiveWeight"] for c in checks if c["availability"] == "available")
    assert round(eff_sum, 2) == 100.0
    manual = round(100 * 0.2941 + 80 * 0.2941 + 100 * 0.2353 + 60 * 0.1765, 2)
    assert abs(overall - manual) <= 0.02


# ---------- TEST 6: Outcome precedence ----------

def test_6_outcome_precedence_flag_beats_high_score():
    # High numerical score on 4 checks (80 pts), but cross-complaint duplicate flag on reuse -> MUST be flagged!
    checks = [
        ei._mk_check("location_proximity", "pass", 100.0, None, "ok"),
        ei._mk_check("scene_similarity", "pass", 100.0, None, "ok"),
        ei._mk_check("image_reuse", "fail", 0.0, None, "dup", inspect_flag="Duplicate across complaints"),
        ei._mk_check("chronology", "pass", 100.0, None, "ok"),
        ei._mk_check("quality_completeness", "pass", 100.0, None, "ok"),
    ]
    overall, outcome, flags = ei.compute_scores_and_outcome(checks)
    assert overall == 80.0
    assert outcome == "flagged_for_human_inspection"
    assert flags == ["Duplicate across complaints"]

    # Blurry quality fail with no inspection flag -> request_better_evidence.
    q_checks = [
        ei._mk_check("location_proximity", "pass", 100.0, None, "ok"),
        ei._mk_check("scene_similarity", "pass", 100.0, None, "ok"),
        ei._mk_check("image_reuse", "pass", 100.0, None, "ok"),
        ei._mk_check("chronology", "pass", 100.0, None, "ok"),
        ei._mk_check("quality_completeness", "fail", 30.0, None, "blurry", failure_reason="blurry"),
    ]
    _, q_outcome, _ = ei.compute_scores_and_outcome(q_checks)
    assert q_outcome == "request_better_evidence"

    # Two warnings/fails -> flagged_for_human_inspection.
    c_checks = [
        ei._mk_check("location_proximity", "warning", 50.0, None, "far"),
        ei._mk_check("scene_similarity", "pass", 100.0, None, "ok"),
        ei._mk_check("image_reuse", "pass", 100.0, None, "ok"),
        ei._mk_check("chronology", "fail", 0.0, None, "old"),
        ei._mk_check("quality_completeness", "pass", 100.0, None, "ok"),
    ]
    _, c_outcome, _ = ei.compute_scores_and_outcome(c_checks)
    assert c_outcome == "flagged_for_human_inspection"


# ---------- TEST 7: Citizen and public privacy ----------

def test_7_citizen_and_public_responses_leak_no_scores_gps_or_duplicates(api, staff):
    owner_tok = resident_token(api, "owner.t3@example.org", "Owner")
    other_rec = _create_with_photo(api, staff, _make_scene_jpeg("before"))
    shared = _make_scene_jpeg("after")
    ev_other = _upload_repair(api, staff["asha"], other_rec["id"], shared, lat=13.1007, lng=77.5963)

    rec = _create_with_photo(api, staff, _make_scene_jpeg("different"), headers=bearer(owner_tok))
    _upload_repair(api, staff["asha"], rec["id"], shared, lat=13.100712, lng=77.596334)

    pub_raw = json.dumps(public(api, rec["id"]))
    verify_raw = json.dumps(api.get(f"{API}/complaints/{rec['id']}/verify").json())
    res_raw = json.dumps(api.get(f"{API}/residents/me/complaints/{rec['id']}", headers=bearer(owner_tok)).json())

    for blob in (pub_raw, verify_raw):
        for secret in (other_rec["id"], ev_other, "overallScore", "effectiveWeight", "weightedContribution",
                       "13.100712", "77.596334", "hammingDistance", "matches", "exif"):
            assert secret not in blob, f"leaked {secret!r} in public/verify response"
    for secret in (other_rec["id"], ev_other, "overallScore", "effectiveWeight", "hammingDistance", "matches"):
        assert secret not in res_raw, f"leaked {secret!r} in resident response"

    pub_ei = public(api, rec["id"])["integritySummary"]
    assert set(pub_ei.keys()) == {"outcome", "label", "explanation", "reasons"}
    assert pub_ei["outcome"] == "flagged_for_human_inspection"


# ---------- TEST 8: Immutable assessment history ----------

@pytest.mark.sqlite_only
def test_8_reassessment_creates_new_immutable_record(api, staff, isolated_db_path):
    rec = _create_with_photo(api, staff, _make_scene_jpeg("before"))
    ev_id = _upload_repair(api, staff["asha"], rec["id"], _make_scene_jpeg("after"), lat=13.1007, lng=77.5963)
    first = api.get(f"{API}/staff/complaints/{rec['id']}/integrity", headers=staff["ravi"]).json()["assessments"][0]

    second_resp = api.post(f"{API}/staff/complaints/{rec['id']}/evidence/{ev_id}/integrity/reassess", headers=staff["ravi"])
    assert second_resp.status_code == 201
    second = second_resp.json()
    assert second["assessmentId"] != first["assessmentId"]

    rep = api.get(f"{API}/staff/complaints/{rec['id']}/integrity", headers=staff["ravi"]).json()
    assert len(rep["assessments"]) == 2
    assert {a["assessmentId"] for a in rep["assessments"]} == {first["assessmentId"], second["assessmentId"]}

    with closing(sqlite3.connect(isolated_db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE evidence_integrity_assessments SET overall_score = 99")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM evidence_integrity_assessments")


# ---------- TEST 9: Task 2 hash-chain integration ----------

def test_9_integrity_assessment_recorded_in_valid_hash_chain(api, staff):
    rec = _create_with_photo(api, staff, _make_scene_jpeg("before"))
    ev_id = _upload_repair(api, staff["asha"], rec["id"], _make_scene_jpeg("after"), lat=13.1007, lng=77.5963)
    assessment = api.get(f"{API}/staff/complaints/{rec['id']}/integrity", headers=staff["ravi"]).json()["assessments"][0]

    verify = api.get(f"{API}/complaints/{rec['id']}/verify").json()
    assert verify["verified"] is True
    assert verify["chainStatus"] == "verified"
    ic_events = [e for e in verify["events"] if e["eventType"] == "evidence_integrity_checked"]
    assert len(ic_events) == 1
    ev = ic_events[0]
    assert ev["eventId"] == assessment["eventId"]
    assert ev["metadata"]["assessmentId"] == assessment["assessmentId"]
    assert ev["metadata"]["evidenceId"] == ev_id
    assert ev["metadata"]["outcome"] == assessment["outcome"]
    assert "overallScore" not in ev["metadata"], "public verify must not expose evidence scores"


# ---------- TEST 10: Supervisor acknowledgement ----------

def test_10_supervisor_must_acknowledge_flag_before_rejecting_dispute_or_provisional_close(api, staff):
    same = _make_scene_jpeg("before")
    rec = _create_with_photo(api, staff, same)
    cid, claim = rec["id"], rec["claim"]
    _upload_repair(api, staff["asha"], cid, same, lat=13.1007, lng=77.5963)
    move(api, staff["asha"], cid, "Marked Resolved", "In Progress", "Closure claimed with same photo")

    # Flagged complaint surfaces in supervisor queue & dashboard.
    flagged_q = api.get(f"{API}/staff/supervisor/complaints?flagged=true", headers=staff["meera"]).json()
    assert [i["id"] for i in flagged_q["items"]] == [cid]
    assert flagged_q["items"][0]["integrityFlagged"] is True
    dash = api.get(f"{API}/staff/supervisor/dashboard", headers=staff["meera"]).json()
    assert dash["closureSummary"]["flaggedEvidence"] == 1

    # Official cannot acknowledge a flag.
    assessment_id = api.get(f"{API}/staff/complaints/{cid}/integrity", headers=staff["ravi"]).json()["unacknowledgedFlags"][0]["assessmentId"]
    act(api, staff["asha"], f"/complaints/{cid}/integrity/acknowledge",
        {"assessmentId": assessment_id, "note": "Official try"}, expect=403)

    # Provisional close blocked server-side until flag acknowledged.
    blocked_prov = act(api, staff["ravi"], f"/complaints/{cid}/provisional-close",
                       {"reason": "7 days silence", "expectedStatus": "Marked Resolved"}, expect=409)
    assert blocked_prov["error"]["code"] == "integrity_acknowledgement_required"

    # Citizen disputes; supervisor rejecting dispute is also blocked until acknowledged.
    respond(api, cid, claim, "Still Present")
    blocked_rej = act(api, staff["ravi"], f"/complaints/{cid}/dispute-decision",
                      {"decision": "reject", "reason": "Tried skipping ack", "expectedStatus": "Disputed"}, expect=409)
    assert blocked_rej["error"]["code"] == "integrity_acknowledgement_required"

    # Supervisor acknowledges flag -> persisted + hash-chained event.
    acked = act(api, staff["ravi"], f"/complaints/{cid}/integrity/acknowledge",
                {"assessmentId": assessment_id, "note": "Inspected full image set manually"})
    assert acked["unacknowledgedFlags"] == []
    assert len(acked["acknowledgements"]) == 1

    verify = api.get(f"{API}/complaints/{cid}/verify").json()
    assert verify["verified"] is True
    assert "integrity_flag_acknowledged" in [e["eventType"] for e in verify["events"]]

    # Now supervisor can decide the dispute!
    decided = act(api, staff["ravi"], f"/complaints/{cid}/dispute-decision",
                  {"decision": "reject", "reason": "Verified manually after review", "expectedStatus": "Disputed"})
    assert decided["status"] == "Marked Resolved"


# ---------- Video evidence honest state (Team Lead addition #1) ----------

def test_video_evidence_returns_honest_not_assessed_state():
    out = ei.assess_evidence(
        evidence_id="ev_vid00000000000000001",
        complaint_id="NCL-2026-VID001",
        media_type="video",
        content_type="video/mp4",
        byte_size=12345,
        repair_bytes=None,
        repair_sha256="a" * 64,
        repair_gps=None,
        complaint_gps={"lat": 13.1, "lng": 77.6},
        complaint_submitted_at="2026-12-29T00:00:00.000Z",
        captured_at=None,
        uploaded_at="2026-12-29T01:00:00.000Z",
    )
    assert out["outcome"] == "not_assessed_video"
    assert out["overallScore"] is None
    assert out["label"] == "Not assessed — video evidence"
    assert out["hasInspectionFlag"] is False
    assert out["checks"] == []
