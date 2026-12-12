"""Comprehensive 18-point Acceptance Test Suite for BECCI Government Schemes & Benefits Directory."""
from __future__ import annotations

import datetime as dt
import os
from fastapi.testclient import TestClient

from app.db import get_engine, session_scope
from app.main import app
from app.migrations import run_migrations
from app.models import AdminUser, MemberAccount, utcnow
from app.schemes_dir.asset_store import store_asset_bytes
from app.schemes_dir.engine_adapter import MockEngineAdapter, run_engine_sync
from app.schemes_dir.models import GovScheme, SchemeAsset, SchemeImportFailure
from app.schemes_dir.seeds import seed_directory_taxonomy
from app.security.auth import generate_member_token, generate_token, hash_password


def _setup_env(client: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    run_migrations(get_engine())
    with session_scope() as db:
        seed_directory_taxonomy(db)
        admin = db.query(AdminUser).filter(AdminUser.username == "schemes_admin").first()
        if not admin:
            admin = AdminUser(username="schemes_admin", password_hash=hash_password("AdminPass2026!"), role="admin", active=True)
            db.add(admin)
            db.flush()
        admin_tok = generate_token(admin.username, admin.role, admin.token_version)

        member = db.query(MemberAccount).filter(MemberAccount.email == "member@becci-test.in").first()
        if not member:
            member = MemberAccount(
                email="member@becci-test.in",
                password_hash=hash_password("MemberPass2026!"),
                display_name="Test Member",
                active=True,
                created_at=utcnow(),
            )
            db.add(member)
            db.flush()
        member_tok = generate_member_token(member.id, member.token_version)
        db.commit()
    return {"Authorization": f"Bearer {admin_tok}"}, {"Authorization": f"Bearer {member_tok}"}


def test_schemes_directory_full_acceptance_suite(monkeypatch, tmp_path):
    from pathlib import Path
    from app.config import get_settings

    real_assets_dir = Path("data/scheme_assets")
    real_before = {p.name for p in real_assets_dir.iterdir() if p.is_file()} if real_assets_dir.exists() else set()

    monkeypatch.setenv("BECCI_SCHEME_ASSETS_DIR", str(tmp_path / "isolated_assets"))
    monkeypatch.setenv("BECCI_ENGINE_API_KEY", "SUPER_SECRET_ENGINE_KEY_999")
    monkeypatch.setenv("BECCI_ENGINE_API_SECRET", "SUPER_SECRET_ENGINE_SECRET_888")
    get_settings.cache_clear()

    client = TestClient(app)
    admin_hdr, member_hdr = _setup_env(client)

    # 1. Import schemes from Mock Engine Adapter (with real structure)
    r_sync1 = client.post(
        "/api/admin/schemes-directory/imports/sync",
        json={"adapter_mode": "mock_api", "sync_mode": "full", "download_remote_assets": False},
        headers=admin_hdr,
    )
    assert r_sync1.status_code == 200
    j1 = r_sync1.json()
    assert j1["status"] == "completed"
    assert j1["records_fetched"] == 3
    assert j1["records_created"] >= 1

    # 5. Re-importing same schemes MUST NOT create duplicates (idempotency)
    r_sync2 = client.post(
        "/api/admin/schemes-directory/imports/sync",
        json={"adapter_mode": "mock_api", "sync_mode": "incremental", "download_remote_assets": False},
        headers=admin_hdr,
    )
    assert r_sync2.status_code == 200
    j2 = r_sync2.json()
    assert j2["records_created"] == 0
    assert j2["records_unchanged"] == 3

    # 2 & 17. Scheme remains available even when Engine sync is disabled / offline
    monkeypatch.setenv("BECCI_ENGINE_SYNC_ENABLED", "false")
    monkeypatch.setenv("BECCI_ENGINE_API_BASE_URL", "http://127.0.0.1:1")
    r_list = client.get("/api/v1/schemes-directory/schemes?q=YASASVI")
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) >= 1
    yasasvi = items[0]
    assert "YASASVI" in yasasvi["name"]

    # 3 & 4. Permanent local logo & PDF document remain downloadable offline
    assert yasasvi["logo"] is not None
    r_logo = client.get(yasasvi["logo"]["url"])
    assert r_logo.status_code == 200
    assert b"<svg" in r_logo.content

    sample_pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
    r_up = client.post(
        f"/api/admin/schemes-directory/schemes/{yasasvi['id']}/assets",
        files={"file": ("guidelines.pdf", sample_pdf, "application/pdf")},
        data={"asset_type": "guideline_pdf", "title": "PM YASASVI Official Guidelines PDF"},
        headers=admin_hdr,
    )
    assert r_up.status_code == 200
    pdf_asset = r_up.json()
    r_pdf = client.get(pdf_asset["url"])
    assert r_pdf.status_code == 200
    assert r_pdf.content.startswith(b"%PDF-")

    # 6. Updating a scheme preserves immutable change history
    r_upd = client.patch(
        f"/api/admin/schemes-directory/schemes/{yasasvi['id']}",
        json={"short_description": "Updated verified summary for AY 2026-27.", "change_summary": "Verified AY 2026-27 wording"},
        headers=admin_hdr,
    )
    assert r_upd.status_code == 200
    r_adm_det = client.get(f"/api/admin/schemes-directory/schemes/{yasasvi['id']}", headers=admin_hdr)
    assert r_adm_det.status_code == 200
    versions = r_adm_det.json()["versions"]
    assert len(versions) >= 2
    assert "short_description" in versions[0]["changed_fields"]

    # 7. Expired schemes are NEVER shown as active/open
    past_date = (dt.date.today() - dt.timedelta(days=10)).isoformat()
    r_exp_create = client.post(
        "/api/admin/schemes-directory/schemes",
        json={
            "name": "Expired Pilot Grant 2025",
            "issuing_department": "Ministry of Testing",
            "short_description": "Past scheme for expiry test.",
            "application_deadline": past_date,
            "state_codes": ["IN-TG"],
            "category_ids": ["cat-msme"],
        },
        headers=admin_hdr,
    )
    assert r_exp_create.status_code == 201
    exp_sc = r_exp_create.json()
    assert exp_sc["is_expired"] is True
    assert exp_sc["application_status"] == "closed"
    r_open = client.get("/api/v1/schemes-directory/schemes?open_only=true&q=Expired Pilot Grant 2025")
    assert r_open.status_code == 200
    assert r_open.json()["total"] == 0

    # 8 & 10. Unverified schemes are clearly identified; Admins can approve & publish
    future_date = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    r_unv = client.post(
        "/api/admin/schemes-directory/schemes",
        json={
            "name": "Telangana Hyderabad MSME Quality Certification Subsidy",
            "issuing_department": "Commissionerate of Industries, Telangana",
            "short_description": "Reimbursement for ISO/ZED quality certifications for MSMEs in Hyderabad.",
            "application_deadline": future_date,
            "state_codes": ["IN-TG"],
            "district_ids": ["in-tg-hyderabad"],
            "category_ids": ["cat-msme", "cat-women"],
            "official_application_url": "https://ipass.telangana.gov.in/",
            "community_eligibility": ["All"],
        },
        headers=admin_hdr,
    )
    assert r_unv.status_code == 201
    unv_sc = r_unv.json()
    assert unv_sc["is_verified"] is False
    assert unv_sc["verification_status"] == "needs_review"

    # 9. Members CANNOT edit or publish official scheme records
    r_forbid = client.post(
        f"/api/admin/schemes-directory/schemes/{unv_sc['id']}/transition",
        json={"action": "publish"},
        headers=member_hdr,
    )
    assert r_forbid.status_code in (401, 403)

    # Admin publishes it
    r_pub = client.post(
        f"/api/admin/schemes-directory/schemes/{unv_sc['id']}/transition",
        json={"action": "publish", "reason": "Verified against TS-iPASS circular"},
        headers=admin_hdr,
    )
    assert r_pub.status_code == 200
    assert r_pub.json()["verification_status"] == "published"
    assert r_pub.json()["is_verified"] is True

    # 11. State & district filtering works
    r_dist = client.get("/api/v1/schemes-directory/schemes?state_code=IN-TG&district_id=in-tg-hyderabad&include_national=false")
    assert r_dist.status_code == 200
    assert any(i["id"] == unv_sc["id"] for i in r_dist.json()["items"])

    # 12. Multi-category filtering works
    r_mcat = client.get("/api/v1/schemes-directory/schemes?category=cat-msme&category=cat-women")
    assert r_mcat.status_code == 200
    assert any(i["id"] == unv_sc["id"] for i in r_mcat.json()["items"])

    # 13 & 14. Search & official application link attribution + URL sanitization
    assert unv_sc["official_application_url"] == "https://ipass.telangana.gov.in/"
    r_xss = client.patch(
        f"/api/admin/schemes-directory/schemes/{unv_sc['id']}",
        json={"official_website_url": "javascript:alert(1)"},
        headers=admin_hdr,
    )
    assert r_xss.status_code == 200
    assert r_xss.json()["official_website_url"] is None

    # 15. API secrets are NEVER exposed in overview or any public response
    r_ov = client.get("/api/admin/schemes-directory/overview", headers=admin_hdr)
    assert r_ov.status_code == 200
    ov_text = r_ov.text
    assert "SUPER_SECRET_ENGINE_KEY_999" not in ov_text
    assert "SUPER_SECRET_ENGINE_SECRET_888" not in ov_text

    # 16. Import failures are recorded and can be retried safely
    r_bad = client.post(
        "/api/admin/schemes-directory/imports/json",
        json={"records": [{"engine_record_id": "bad:1", "name": ""}]},
        headers=admin_hdr,
    )
    assert r_bad.status_code == 200
    assert r_bad.json()["records_failed"] == 1
    r_imps = client.get("/api/admin/schemes-directory/imports", headers=admin_hdr)
    failures = r_imps.json()["failures"]
    bad_f = next(f for f in failures if f["engine_record_id"] == "bad:1")
    # Fix payload and safely retry
    with session_scope() as db:
        f_row = db.get(SchemeImportFailure, bad_f["id"])
        f_row.raw_payload = {"engine_record_id": "bad:1", "name": "Recovered Official MSME Support Scheme", "state": "Telangana"}
        db.commit()
    r_retry = client.post(f"/api/admin/schemes-directory/imports/failures/{bad_f['id']}/retry", headers=admin_hdr)
    assert r_retry.status_code == 200
    assert r_retry.json()["success"] is True

    # Bonus: Check My Eligibility + Bookmarks + Issue Report
    r_elig = client.post(
        f"/api/v1/schemes-directory/schemes/{yasasvi['slug']}/check-eligibility",
        json={"state_code": "IN-TG", "community": "OBC", "annual_income_inr": 200000},
    )
    assert r_elig.status_code == 200
    assert r_elig.json()["result"] in ("likely_eligible", "potentially_eligible")
    assert "final decision" in r_elig.json()["disclaimer"].lower()

    r_elig_no = client.post(
        f"/api/v1/schemes-directory/schemes/{yasasvi['slug']}/check-eligibility",
        json={"state_code": "IN-TG", "community": "General", "annual_income_inr": 900000},
    )
    assert r_elig_no.status_code == 200
    assert r_elig_no.json()["result"] == "not_eligible"

    r_bm = client.post("/api/v1/schemes-directory/bookmarks", json={"scheme_id": yasasvi["id"]}, headers=member_hdr)
    assert r_bm.status_code == 200
    r_bms = client.get("/api/v1/schemes-directory/bookmarks", headers=member_hdr)
    assert any(b["scheme"]["id"] == yasasvi["id"] for b in r_bms.json()["items"])

    r_rep = client.post(
        f"/api/v1/schemes-directory/schemes/{yasasvi['slug']}/report",
        json={"issue_type": "outdated_deadline", "details": "Official portal extended date by 15 days."},
    )
    assert r_rep.status_code == 200
    assert r_rep.json()["status"] == "received"

    # Verify real data/scheme_assets/ was NEVER modified by tests
    real_after = {p.name for p in real_assets_dir.iterdir() if p.is_file()} if real_assets_dir.exists() else set()
    assert real_after == real_before
    get_settings.cache_clear()


def test_all_36_indian_states_and_uts_inference():
    """Verifies infer_state_codes() across all 28 States + 8 UTs, variants, national, multi-state, and district scope."""
    from app.schemes_dir.engine_adapter import infer_state_codes
    from app.schemes_dir.seeds import INDIA_STATES

    subnational = [(code, name) for code, name, kind, _ in INDIA_STATES if kind != "national"]
    assert len(subnational) == 36, f"Expected 36 Indian states & UTs, found {len(subnational)}"

    # 1. Every single state/UT resolves by exact name and by official ISO code
    for code, name in subnational:
        lvl_name, codes_name = infer_state_codes({"name": f"MSME Support Scheme - {name}", "state": name})
        assert lvl_name == "state" and codes_name == [code], (code, name, lvl_name, codes_name)

        lvl_code, codes_code = infer_state_codes({"name": "Entrepreneur Subsidy", "state": code})
        assert lvl_code == "state" and codes_code == [code], (code, lvl_code, codes_code)

        lvl_explicit, codes_explicit = infer_state_codes({"name": "Regional Scheme", "state_codes": [code]})
        assert lvl_explicit == "state" and codes_explicit == [code]

    # 2. Common state-name variants and legacy codes
    variants = [
        ("Orissa", "IN-OR"),
        ("Pondicherry", "IN-PY"),
        ("NCT of Delhi", "IN-DL"),
        ("New Delhi", "IN-DL"),
        ("Jammu & Kashmir", "IN-JK"),
        ("J&K", "IN-JK"),
        ("Telangana State", "IN-TG"),
        ("IN-TS", "IN-TG"),
        ("IN-OD", "IN-OR"),
        ("IN-UK", "IN-UT"),
        ("IN-CG", "IN-CT"),
        ("Uttaranchal", "IN-UT"),
        ("Chhatisgarh", "IN-CT"),
        ("Andaman & Nicobar", "IN-AN"),
        ("Daman & Diu", "IN-DN"),
    ]
    for variant, expected in variants:
        lvl, codes = infer_state_codes({"name": "State Welfare Scheme", "state": variant})
        assert lvl == "state" and codes == [expected], (variant, lvl, codes)

    # 3. National schemes remain strictly national (never tagged to all 36 states)
    for nat in [
        {"name": "PMEGP – PM Employment Generation Programme", "state": "All India", "geographical_scope": "pan_india"},
        {"name": "PM Vishwakarma Yojana", "state": "National"},
        {"name": "Startup India Seed Fund Scheme", "state": ""},
    ]:
        lvl, codes = infer_state_codes(nat)
        assert lvl == "national" and codes == ["IN-ALL"], (nat, lvl, codes)

    # 4. Multi-state applicability
    lvl_m, codes_m = infer_state_codes({"name": "PM USP Special Scholarship for Jammu Kashmir and Ladakh", "state": "Jammu and Kashmir, Ladakh"})
    assert lvl_m == "multi_state" and set(codes_m) == {"IN-JK", "IN-LA"}

    lvl_m2, codes_m2 = infer_state_codes({"name": "Deccan Corridor MSME Support", "state_codes": ["IN-TG", "IN-AP", "IN-KA"]})
    assert lvl_m2 == "multi_state" and codes_m2 == ["IN-TG", "IN-AP", "IN-KA"]

    # 5. District-level applicability preserved
    lvl_d, codes_d = infer_state_codes({"name": "Warangal Artisan Cluster Grant", "state": "Telangana", "district_ids": ["dist-tg-warangal"]})
    assert lvl_d == "district" and codes_d == ["IN-TG"]


def test_admin_authentication_and_rbac_flow():
    """Verifies POST /api/admin/auth/login, invalid creds, unauthorized access, member restriction, and expiry/revocation."""
    import hashlib
    import hmac
    import time
    from app.config import get_settings

    client = TestClient(app)
    admin_hdr, member_hdr = _setup_env(client)

    # Valid login against canonical backend endpoint
    r_ok = client.post("/api/admin/auth/login", json={"username": "admin", "password": "TestAdminPassword2026!"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["access_token"] and body["role"] == "admin" and body["username"] == "admin"

    # Invalid credentials -> 401
    r_bad = client.post("/api/admin/auth/login", json={"username": "admin", "password": "WrongPassword999!"})
    assert r_bad.status_code == 401

    # Unauthorized access -> 401
    assert client.get("/api/admin/schemes-directory/overview").status_code == 401

    # Ordinary member token cannot access admin endpoints -> 401/403
    assert client.get("/api/admin/schemes-directory/overview", headers=member_hdr).status_code in (401, 403)
    assert client.post("/api/admin/schemes-directory/schemes", json={"name": "Member Hack"}, headers=member_hdr).status_code in (401, 403)

    # Valid admin token works
    tok_hdr = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.get("/api/admin/schemes-directory/overview", headers=tok_hdr).status_code == 200

    # Expired token -> 401
    s = get_settings()
    exp_payload = f"admin|admin|0|{int(time.time()) - 60}"
    exp_sig = hmac.new(s.secret_key.encode("utf-8"), exp_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    expired_hdr = {"Authorization": f"Bearer {exp_payload}|{exp_sig}"}
    r_exp = client.get("/api/admin/schemes-directory/overview", headers=expired_hdr)
    assert r_exp.status_code == 401
    assert "expired" in r_exp.json()["detail"].lower()


def test_production_secret_hardening(monkeypatch):
    """Verifies production startup fails fast if secret_key is default or admin password is missing."""
    import pytest
    from app.config import get_settings
    from app.security.auth import bootstrap_admin_user

    # Case 1: Production with default dev secret_key -> fail safely
    monkeypatch.setenv("BECCI_ENV", "production")
    monkeypatch.setenv("BECCI_SECRET_KEY", "CHANGE-ME-dev-only-secret")
    monkeypatch.setenv("BECCI_ADMIN_PASSWORD", "")
    get_settings.cache_clear()
    with session_scope() as db:
        with pytest.raises(RuntimeError, match="BECCI_SECRET_KEY"):
            bootstrap_admin_user(db)

    # Case 2: Production with strong secret_key and existing active admin -> succeeds without needing password again
    monkeypatch.setenv("BECCI_SECRET_KEY", "a-very-strong-production-secret-key-64-chars-minimum-value")
    get_settings.cache_clear()
    with session_scope() as db:
        assert bootstrap_admin_user(db) is None

    monkeypatch.setenv("BECCI_ENV", "test")
    get_settings.cache_clear()
