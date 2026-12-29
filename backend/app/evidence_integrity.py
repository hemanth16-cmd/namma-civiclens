"""Deterministic, explainable Evidence Integrity Score engine (Task 3).

Performs five preliminary technical checks on submitted repair evidence using the existing
imaging stack (Pillow + NumPy + OpenCV-compatible arrays) and geo.haversine_m:

  A. Location proximity         (25% illustrative weight)
  B. Before/after scene match   (25% illustrative weight)
  C. Image-reuse detection      (20% illustrative weight)
  D. Chronology consistency     (15% illustrative weight)
  E. Quality and completeness   (15% illustrative weight)

Important honesty rules:
- Illustrative prototype weights, NOT validated forensic probabilities.
- Unavailable checks (`not_available`) are excluded and remaining weights are renormalised
  to sum to exactly 100.00%. Missing metadata is never silently scored as zero.
- Human-inspection flags always take precedence over numerical scores.
- Video evidence returns an honest `not_assessed_video` state with `score = None`, never
  a fabricated score and never a silent pass.
- Never declares evidence genuine or fraudulent, and never proves physical repair occurred.
"""

import io
import math
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from . import geo

ALGORITHM_VERSION = "integrity-v1"
DISCLAIMER = "Illustrative prototype weights, not validated forensic probabilities."
MAX_PIXELS = 60_000_000

BASE_WEIGHTS: dict[str, float] = {
    "location_proximity": 25.0,
    "scene_similarity": 25.0,
    "image_reuse": 20.0,
    "chronology": 15.0,
    "quality_completeness": 15.0,
}

CHECK_NAMES: dict[str, str] = {
    "location_proximity": "Location proximity",
    "scene_similarity": "Before/after scene similarity",
    "image_reuse": "Image-reuse detection",
    "chronology": "Chronology consistency",
    "quality_completeness": "Quality and completeness",
}

THRESHOLDS: dict[str, float | int] = {
    "location_pass_m": 150.0,
    "location_warn_m": 300.0,
    "scene_identical_hamming": 2,
    "scene_identical_similarity": 0.995,
    "scene_min_similarity": 0.35,
    "reuse_exact_hamming": 0,
    "reuse_near_hamming": 8,
    "clock_skew_seconds": 600,
    "min_dimension_px": 320,
    "min_sharpness": 20.0,
    "min_brightness": 35.0,
    "max_brightness": 225.0,
    "max_pixels": MAX_PIXELS,
}

OUTCOME_LABELS: dict[str, str] = {
    "passes_preliminary_checks": "Passes preliminary checks",
    "request_better_evidence": "Request better evidence",
    "flagged_for_human_inspection": "Flagged for human inspection",
    "not_assessed_video": "Not assessed — video evidence",
}


def _rational(value) -> float:
    if isinstance(value, tuple) and len(value) == 2:
        return value[0] / value[1] if value[1] else math.nan
    return float(value)


def _extract_exif_gps(img: Image.Image) -> tuple[float, float] | None:
    try:
        gps = img.getexif().get_ifd(0x8825)
        if not gps or 2 not in gps or 4 not in gps:
            return None

        def deg(dms, ref, neg):
            d, m, s = (_rational(v) for v in dms)
            val = d + m / 60 + s / 3600
            return -val if str(ref).upper().startswith(neg) else val

        lat = deg(gps[2], gps.get(1, "N"), "S")
        lng = deg(gps[4], gps.get(3, "E"), "W")
    except Exception:
        return None
    if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    if lat == 0 and lng == 0:
        return None
    return lat, lng


def _extract_exif_timestamp(img: Image.Image) -> str | None:
    """Read DateTimeOriginal (tag 36867) or DateTime (tag 306) as an unverified claim string."""
    try:
        exif = img.getexif()
        raw = None
        if hasattr(exif, "get_ifd"):
            exif_ifd = exif.get_ifd(0x8769) or {}
            raw = exif_ifd.get(36867) or exif_ifd.get(36868)
        raw = raw or exif.get(306)
        if not raw or not isinstance(raw, str):
            return None
        # Standard EXIF format: "YYYY:MM:DD HH:MM:SS" (no timezone unless offset tag present).
        dt = datetime.strptime(raw.strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except Exception:
        return None


def _parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def decode_image_safe(data: bytes | None, content_type: str | None = None) -> tuple[Image.Image | None, dict]:
    """Safely decode untrusted image bytes. Returns (PIL RGB Image or None, info dict)."""
    info: dict[str, Any] = {"ok": False, "error": None, "width": None, "height": None, "exifGps": None, "exifTimestamp": None}
    if not data:
        info["error"] = "empty_file"
        return None, info
    if content_type and not content_type.startswith("image/"):
        info["error"] = "unsupported_media_type"
        return None, info
    if data[:3] != b"\xff\xd8\xff":
        info["error"] = "invalid_signature"
        return None, info
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format != "JPEG":
                info["error"] = "unsupported_format"
                return None, info
            w, h = probe.size
            if w <= 0 or h <= 0 or w * h > MAX_PIXELS:
                info["error"] = "image_dimensions_exceeded"
                return None, info
            info["exifGps"] = _extract_exif_gps(probe)
            info["exifTimestamp"] = _extract_exif_timestamp(probe)
            img = ImageOps.exif_transpose(probe).convert("RGB")
            img.load()
            info["width"], info["height"] = img.size
            info["ok"] = True
            return img, info
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        info["error"] = "corrupted_or_undecodable"
        return None, info


def compute_dhash(img: Image.Image) -> str:
    """64-bit difference hash (dHash) as 16 lowercase hex chars."""
    gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    arr = np.asarray(gray, dtype=np.int16)
    diff = arr[:, 1:] > arr[:, :-1]
    bits = 0
    for b in diff.flatten():
        bits = (bits << 1) | int(b)
    return f"{bits:016x}"


def phash_prefix(phash: str | None) -> str | None:
    if not phash or len(phash) < 4:
        return None
    return phash[:4]


def hamming_distance(h1: str, h2: str) -> int:
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except (ValueError, TypeError):
        return 64


def compute_histogram(img: Image.Image) -> np.ndarray:
    """Normalised 32-bin grayscale histogram for coarse scene similarity."""
    gray = img.convert("L")
    gray.thumbnail((256, 256))
    arr = np.asarray(gray, dtype=np.uint8)
    hist, _ = np.histogram(arr, bins=32, range=(0, 256))
    hist = hist.astype(np.float64)
    norm = np.linalg.norm(hist)
    return hist / norm if norm > 0 else hist


def _histogram_similarity(img_a: Image.Image, img_b: Image.Image) -> float:
    ha = compute_histogram(img_a)
    hb = compute_histogram(img_b)
    sim = float(np.dot(ha, hb))
    return max(0.0, min(1.0, sim))


def _check_location(complaint_gps: dict | None, repair_gps: dict | None, exif_gps: tuple[float, float] | None) -> dict:
    cid = "location_proximity"
    c_lat = complaint_gps.get("lat") if isinstance(complaint_gps, dict) else None
    c_lng = complaint_gps.get("lng") if isinstance(complaint_gps, dict) else None
    r_lat = r_lng = None
    source = None
    if isinstance(repair_gps, dict) and repair_gps.get("lat") is not None and repair_gps.get("lng") is not None:
        r_lat, r_lng = float(repair_gps["lat"]), float(repair_gps["lng"])
        source = repair_gps.get("sourceType") or "supplied_gps"
    elif exif_gps is not None:
        r_lat, r_lng = exif_gps
        source = "exif"

    if c_lat is None or c_lng is None or r_lat is None or r_lng is None:
        return _mk_check(
            cid, "not_available", None, None,
            "Repair evidence GPS coordinates are unavailable; location proximity could not be checked.",
        )
    try:
        dist = round(geo.haversine_m(float(c_lat), float(c_lng), float(r_lat), float(r_lng)), 1)
    except (TypeError, ValueError):
        return _mk_check(cid, "not_available", None, None, "Location coordinates could not be compared.")

    pass_m = float(THRESHOLDS["location_pass_m"])
    warn_m = float(THRESHOLDS["location_warn_m"])
    measurement = {"distanceM": dist, "passThresholdM": pass_m, "warnThresholdM": warn_m, "source": source}
    if dist <= pass_m:
        return _mk_check(cid, "pass", 100.0, measurement,
                         f"Repair evidence coordinates ({source}) are ~{dist} m from the complaint pin (within {int(pass_m)} m).")
    if dist <= warn_m:
        return _mk_check(cid, "warning", 50.0, measurement,
                         f"Repair evidence coordinates ({source}) are ~{dist} m from the complaint pin (between {int(pass_m)} m and {int(warn_m)} m).")
    return _mk_check(cid, "fail", 0.0, measurement,
                     f"Repair evidence coordinates ({source}) are ~{dist} m from the complaint pin (exceeds {int(warn_m)} m threshold).",
                     failure_reason="location_mismatch", inspect_flag="Location is inconsistent with the complaint pin.")


def _check_scene(orig_img: Image.Image | None, orig_sha256: str | None, orig_phash: str | None,
                 repair_img: Image.Image | None, repair_sha256: str | None, repair_phash: str | None) -> dict:
    cid = "scene_similarity"
    if repair_img is None:
        return _mk_check(cid, "not_available", None, None,
                         "Repair image could not be decoded for before/after scene comparison.")
    if orig_img is None and not (orig_sha256 and repair_sha256 and orig_sha256 == repair_sha256):
        return _mk_check(cid, "not_available", None, None,
                         "Original complaint photograph is unavailable for before/after scene comparison.")

    if orig_sha256 and repair_sha256 and orig_sha256 == repair_sha256:
        return _mk_check(
            cid, "warning", 15.0,
            {"exactSameBytes": True, "phashDistance": 0, "combinedSimilarity": 1.0},
            "Submitted repair photo is byte-identical to the original complaint photo; a repair submission should show a new state.",
            failure_reason="identical_before_after",
            inspect_flag="Repair image is identical to the original complaint image.",
        )

    op = orig_phash or compute_dhash(orig_img)
    rp = repair_phash or compute_dhash(repair_img)
    hdist = hamming_distance(op, rp)
    phash_sim = max(0.0, 1.0 - (hdist / 64.0))
    hist_sim = _histogram_similarity(orig_img, repair_img)
    combined = round(0.5 * phash_sim + 0.5 * hist_sim, 4)
    measurement = {
        "phashDistance": hdist,
        "phashSimilarity": round(phash_sim, 4),
        "histogramSimilarity": round(hist_sim, 4),
        "combinedSimilarity": combined,
        "minSimilarityThreshold": float(THRESHOLDS["scene_min_similarity"]),
    }

    if hdist <= int(THRESHOLDS["scene_identical_hamming"]) or combined >= float(THRESHOLDS["scene_identical_similarity"]):
        return _mk_check(
            cid, "warning", 20.0, measurement,
            f"Repair image is suspiciously identical/near-identical to the original complaint image (dHash distance {hdist}, similarity {combined:.2f}).",
            failure_reason="near_identical_before_after",
            inspect_flag="Repair image is nearly identical to the original complaint image.",
        )
    if combined < float(THRESHOLDS["scene_min_similarity"]):
        return _mk_check(
            cid, "warning", 25.0, measurement,
            f"Before and after photographs appear to show substantially different scenes (combined similarity {combined:.2f} < {THRESHOLDS['scene_min_similarity']}).",
            failure_reason="different_scene",
            inspect_flag="Before/after scenes appear substantially different.",
        )
    score = round(min(100.0, 70.0 + (combined - float(THRESHOLDS["scene_min_similarity"])) / (1.0 - float(THRESHOLDS["scene_min_similarity"])) * 30.0), 1)
    return _mk_check(
        cid, "pass", score, measurement,
        f"Before/after photographs appear visually consistent with the same general scene without being identical (similarity {combined:.2f}, dHash distance {hdist}).",
    )


def _check_reuse(repair_evidence_id: str, repair_complaint_id: str, repair_sha256: str | None,
                 repair_phash: str | None, candidates: list[dict]) -> dict:
    """Compare stored SHA-256 and 64-bit perceptual hash against prior evidence across complaints."""
    cid = "image_reuse"
    if not repair_sha256 and not repair_phash:
        return _mk_check(cid, "not_available", None, None, "No hash available for image-reuse detection.")

    exact_cross: list[dict] = []
    near_cross: list[dict] = []
    same_case_dup: list[dict] = []
    near_thresh = int(THRESHOLDS["reuse_near_hamming"])
    exact_thresh = int(THRESHOLDS["reuse_exact_hamming"])

    for cand in candidates:
        other_ev = cand.get("evidenceId")
        if not other_ev or other_ev == repair_evidence_id:
            continue
        other_cid = cand.get("complaintId")
        is_cross = other_cid != repair_complaint_id
        other_sha = cand.get("sha256")
        other_ph = cand.get("phash")
        is_exact_bytes = bool(repair_sha256 and other_sha and repair_sha256 == other_sha)
        hdist = hamming_distance(repair_phash, other_ph) if (repair_phash and other_ph) else None
        is_exact_phash = (hdist is not None and hdist <= exact_thresh)
        if is_exact_bytes or is_exact_phash:
            entry = {"evidenceId": other_ev, "complaintId": other_cid, "role": cand.get("role"),
                     "matchType": "exact_bytes" if is_exact_bytes else "exact_phash",
                     "hammingDistance": 0 if is_exact_bytes else hdist}
            (exact_cross if is_cross else same_case_dup).append(entry)
        elif hdist is not None and hdist <= near_thresh:
            entry = {"evidenceId": other_ev, "complaintId": other_cid, "role": cand.get("role"),
                     "matchType": "near_phash", "hammingDistance": hdist}
            (near_cross if is_cross else same_case_dup).append(entry)

    if exact_cross:
        return _mk_check(
            cid, "fail", 0.0,
            {"matchCount": len(exact_cross), "nearThreshold": near_thresh, "matches": exact_cross[:10]},
            f"Exact match found with {len(exact_cross)} evidence item(s) on other complaint(s). Flagged for human inspection (not automatically rejected).",
            failure_reason="cross_complaint_exact_duplicate",
            inspect_flag="Evidence matches an image already submitted on another complaint.",
        )
    if near_cross:
        return _mk_check(
            cid, "warning", 35.0,
            {"matchCount": len(near_cross), "nearThreshold": near_thresh, "matches": near_cross[:10]},
            f"Near-duplicate perceptual hash match found with {len(near_cross)} evidence item(s) on other complaint(s) (Hamming ≤ {near_thresh}).",
            failure_reason="cross_complaint_near_duplicate",
            inspect_flag="Evidence appears visually similar to an image submitted on another complaint.",
        )
    if same_case_dup:
        # Exclude original photo matches already surfaced by Check B unless there are repair repeats.
        repair_repeats = [m for m in same_case_dup if m.get("role") == "repair"]
        if repair_repeats:
            return _mk_check(
                cid, "warning", 40.0,
                {"matchCount": len(repair_repeats), "nearThreshold": near_thresh, "matches": repair_repeats[:10]},
                f"Matches {len(repair_repeats)} earlier repair evidence submission(s) on this same complaint.",
                failure_reason="repeated_submission_same_complaint",
                inspect_flag="Repair image repeats an earlier submission on this complaint.",
            )
    return _mk_check(
        cid, "pass", 100.0,
        {"matchCount": 0, "nearThreshold": near_thresh, "candidatesChecked": len(candidates)},
        "No matching or near-duplicate perceptual hashes found across prior complaints.",
    )


def _check_chronology(complaint_submitted_at: str | None, captured_at: str | None, exif_timestamp: str | None,
                      uploaded_at: str | None, closure_claimed_at: str | None) -> dict:
    cid = "chronology"
    skew_s = int(THRESHOLDS["clock_skew_seconds"])
    sub_dt = _parse_iso(complaint_submitted_at)
    up_dt = _parse_iso(uploaded_at)
    claim_dt = _parse_iso(closure_claimed_at)
    # EXIF/captured timestamp is treated strictly as an unverified claim, never proof.
    cap_source = "exif" if exif_timestamp else ("capturedAt" if captured_at else None)
    cap_raw = exif_timestamp or captured_at
    cap_dt = _parse_iso(cap_raw)

    measurement = {
        "complaintSubmittedAt": complaint_submitted_at,
        "claimedCaptureAt": cap_raw,
        "claimedCaptureSource": cap_source,
        "serverUploadedAt": uploaded_at,
        "closureClaimedAt": closure_claimed_at,
        "clockSkewToleranceSeconds": skew_s,
        "exifNote": "EXIF timestamps are unverified claims, not proof.",
    }

    if cap_dt is None or sub_dt is None:
        return _mk_check(
            cid, "not_available", None, measurement,
            "No EXIF or capture timestamp supplied; server upload time is recorded separately and never substituted as a capture claim.",
        )

    if (sub_dt - cap_dt).total_seconds() > skew_s:
        return _mk_check(
            cid, "fail", 0.0, measurement,
            f"Claimed capture timestamp ({cap_raw}) predates complaint submission ({complaint_submitted_at}) by more than {skew_s // 60} minutes.",
            failure_reason="predates_complaint",
        )
    if claim_dt is not None and up_dt is not None and (up_dt - claim_dt).total_seconds() > skew_s:
        return _mk_check(
            cid, "fail", 20.0, measurement,
            f"Repair evidence was uploaded ({uploaded_at}) after the closure claim it is supposed to support ({closure_claimed_at}).",
            failure_reason="uploaded_after_closure_claim",
        )
    if up_dt is not None and (cap_dt - up_dt).total_seconds() > skew_s:
        return _mk_check(
            cid, "warning", 50.0, measurement,
            f"Claimed capture timestamp ({cap_raw}) is ahead of the server upload time ({uploaded_at}).",
            failure_reason="future_capture_claim",
        )
    return _mk_check(
        cid, "pass", 100.0, measurement,
        "Claimed capture timestamp is consistent with complaint submission and server upload times (EXIF treated as a claim, not proof).",
    )


def _check_quality(img: Image.Image | None, decode_info: dict, byte_size: int) -> dict:
    cid = "quality_completeness"
    if byte_size <= 0:
        return _mk_check(cid, "fail", 0.0, {"problems": ["empty_file"]},
                         "Submitted evidence file is empty.", failure_reason="empty_file")
    if img is None:
        err = decode_info.get("error") or "corrupted_or_undecodable"
        return _mk_check(cid, "fail", 0.0, {"problems": [err], "byteSize": byte_size},
                         f"Submitted image could not be decoded ({err.replace('_', ' ')}). Upload a clear, valid JPEG photograph.",
                         failure_reason=err)

    w, h = img.size
    gray = img.convert("L")
    gray.thumbnail((800, 800))
    arr = np.asarray(gray, dtype=np.float32)
    lap = arr[1:-1, 1:-1] * -4 + arr[:-2, 1:-1] + arr[2:, 1:-1] + arr[1:-1, :-2] + arr[1:-1, 2:]
    brightness = round(float(arr.mean()), 1)
    sharpness = round(float(lap.var()), 1)
    problems = []
    if min(w, h) < int(THRESHOLDS["min_dimension_px"]):
        problems.append("low_resolution")
    if brightness < float(THRESHOLDS["min_brightness"]):
        problems.append("too_dark")
    elif brightness > float(THRESHOLDS["max_brightness"]):
        problems.append("overexposed")
    if sharpness < float(THRESHOLDS["min_sharpness"]):
        problems.append("blurry")

    measurement = {
        "width": w, "height": h, "byteSize": byte_size,
        "brightness": brightness, "sharpness": sharpness,
        "problems": problems,
    }
    if problems:
        readable = ", ".join(p.replace("_", " ") for p in problems)
        return _mk_check(
            cid, "fail", 30.0, measurement,
            f"Image quality check failed ({readable}). Upload a clearer, higher-resolution photograph.",
            failure_reason=problems[0],
        )
    return _mk_check(
        cid, "pass", 100.0, measurement,
        f"Image decoded cleanly ({w}×{h}, sharpness {sharpness}, brightness {brightness}). Clear imagery does not prove repair occurred.",
    )


def _mk_check(check_id: str, status: str, score: float | None, measurement: dict | None, explanation: str,
              *, failure_reason: str | None = None, inspect_flag: str | None = None) -> dict:
    return {
        "id": check_id,
        "name": CHECK_NAMES[check_id],
        "availability": "not_available" if status == "not_available" else "available",
        "status": status,
        "originalWeight": BASE_WEIGHTS[check_id],
        "effectiveWeight": 0.0,
        "score": round(score, 2) if score is not None else None,
        "weightedContribution": 0.0,
        "measurement": measurement,
        "explanation": explanation,
        "failureReason": failure_reason,
        "_inspectFlag": inspect_flag,
    }


def compute_scores_and_outcome(checks: list[dict]) -> tuple[float | None, str, list[str]]:
    """Renormalise available weights to sum to exactly 100.00%, compute weighted score, and apply outcome precedence."""
    available = [c for c in checks if c["availability"] == "available" and c["score"] is not None]
    if not available:
        return None, "request_better_evidence", []

    total_orig = sum(Decimal(str(c["originalWeight"])) for c in available)
    allocated = Decimal("0.00")
    for idx, c in enumerate(available):
        if idx < len(available) - 1:
            eff = (Decimal(str(c["originalWeight"])) * Decimal("100") / total_orig).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            allocated += eff
        else:
            eff = Decimal("100.00") - allocated
        contrib = (Decimal(str(c["score"])) * eff / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        c["effectiveWeight"] = float(eff)
        c["weightedContribution"] = float(contrib)

    for c in checks:
        if c["availability"] != "available":
            c["effectiveWeight"] = 0.0
            c["weightedContribution"] = 0.0

    overall = float(sum(Decimal(str(c["weightedContribution"])) for c in available).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    overall = max(0.0, min(100.0, overall))

    inspect_flags = [c["_inspectFlag"] for c in checks if c.get("_inspectFlag")]
    warn_or_fail_count = sum(1 for c in checks if c["status"] in ("warning", "fail"))
    actionable_fail = any(
        c["status"] == "fail" and c["id"] in ("quality_completeness", "chronology")
        for c in checks
    )

    # Deterministic precedence: inspection flags ALWAYS beat numerical score thresholds.
    if inspect_flags or warn_or_fail_count >= 2:
        outcome = "flagged_for_human_inspection"
        if not inspect_flags:
            inspect_flags.append("Multiple preliminary checks reported warnings or failures.")
    elif actionable_fail:
        outcome = "request_better_evidence"
    else:
        outcome = "passes_preliminary_checks"

    for c in checks:
        c.pop("_inspectFlag", None)
    return overall, outcome, inspect_flags


def assess_evidence(
    *,
    evidence_id: str,
    complaint_id: str,
    media_type: str,
    content_type: str,
    byte_size: int,
    repair_bytes: bytes | None,
    repair_sha256: str | None,
    repair_gps: dict | None,
    complaint_gps: dict | None,
    complaint_submitted_at: str | None,
    captured_at: str | None,
    uploaded_at: str | None,
    closure_claimed_at: str | None = None,
    original_bytes: bytes | None = None,
    original_content_type: str | None = None,
    original_sha256: str | None = None,
    original_phash: str | None = None,
    reuse_candidates: list[dict] | None = None,
) -> dict:
    """Run all five checks on one repair evidence item and return an auditable assessment dict."""
    if media_type == "video" or (content_type and content_type.startswith("video/")):
        return {
            "algorithmVersion": ALGORITHM_VERSION,
            "outcome": "not_assessed_video",
            "label": OUTCOME_LABELS["not_assessed_video"],
            "overallScore": None,
            "disclaimer": DISCLAIMER,
            "phash": None,
            "checks": [],
            "thresholds": dict(THRESHOLDS),
            "inspectionFlags": [],
            "hasInspectionFlag": False,
            "citizenSummary": {
                "outcome": "not_assessed_video",
                "label": OUTCOME_LABELS["not_assessed_video"],
                "explanation": "Automated preliminary image checks apply only to still JPEG photos. Video evidence requires manual staff review.",
                "reasons": [],
            },
        }

    repair_img, repair_info = decode_image_safe(repair_bytes, content_type)
    repair_phash = compute_dhash(repair_img) if repair_img is not None else None

    orig_img = None
    if original_bytes is not None:
        orig_img, _ = decode_image_safe(original_bytes, original_content_type)
    computed_orig_phash = original_phash or (compute_dhash(orig_img) if orig_img is not None else None)

    checks = [
        _check_location(complaint_gps, repair_gps, repair_info.get("exifGps")),
        _check_scene(orig_img, original_sha256, computed_orig_phash, repair_img, repair_sha256, repair_phash),
        _check_reuse(evidence_id, complaint_id, repair_sha256, repair_phash, reuse_candidates or []),
        _check_chronology(complaint_submitted_at, captured_at, repair_info.get("exifTimestamp"), uploaded_at, closure_claimed_at),
        _check_quality(repair_img, repair_info, byte_size),
    ]
    overall, outcome, inspect_flags = compute_scores_and_outcome(checks)

    # Strictly citizen-safe summary: no scores, weights, GPS, duplicate IDs, EXIF, or diagnostics.
    citizen_reasons = []
    if outcome == "request_better_evidence":
        for c in checks:
            if c["status"] == "fail" and c["id"] == "quality_completeness":
                citizen_reasons.append(c["explanation"])
            elif c["status"] == "fail" and c["id"] == "chronology":
                citizen_reasons.append("The submitted evidence timestamp does not match the complaint timeline.")
        citizen_explanation = "Please submit clearer or updated repair evidence addressing the listed issue(s)."
    elif outcome == "flagged_for_human_inspection":
        citizen_explanation = "This repair evidence has been flagged for human review by a supervisor before verification."
    else:
        citizen_explanation = "Submitted repair evidence passed preliminary automated checks. This does not confirm physical repair."

    return {
        "algorithmVersion": ALGORITHM_VERSION,
        "outcome": outcome,
        "label": OUTCOME_LABELS[outcome],
        "overallScore": overall,
        "disclaimer": DISCLAIMER,
        "phash": repair_phash,
        "checks": checks,
        "thresholds": dict(THRESHOLDS),
        "inspectionFlags": inspect_flags,
        "hasInspectionFlag": outcome == "flagged_for_human_inspection",
        "citizenSummary": {
            "outcome": outcome,
            "label": OUTCOME_LABELS[outcome],
            "explanation": citizen_explanation,
            "reasons": citizen_reasons,
        },
    }
