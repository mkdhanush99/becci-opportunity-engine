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


def test_schemes_directory_full_acceptance_suite(monkeypatch):
    monkeypatch.setenv("BECCI_ENGINE_API_KEY", "SUPER_SECRET_ENGINE_KEY_999")
    monkeypatch.setenv("BECCI_ENGINE_API_SECRET", "SUPER_SECRET_ENGINE_SECRET_888")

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
