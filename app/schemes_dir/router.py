"""FastAPI routers for the permanent BECCI Government Schemes & Benefits Directory.

- Public / Member Router: /api/v1/schemes-directory
- Admin RBAC Router:      /api/admin/schemes-directory
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db import get_db
from app.enums import AdminRole
from app.models import AdminUser, AuditLog, BusinessProfile, MemberAccount, new_id, utcnow
from app.security.auth import get_current_member, require_role
from app.schemes_dir.asset_store import (
    ALLOWED_MIME_TYPES,
    MAX_ASSET_BYTES,
    ensure_scheme_emblem,
    resolve_asset_file_path,
    sanitize_text,
    sanitize_url,
    store_asset_bytes,
)
from app.schemes_dir.eligibility import DISCLAIMER, evaluate_scheme_eligibility
from app.schemes_dir.engine_adapter import (
    _fingerprint,
    _snapshot_scheme,
    _unique_slug,
    compute_application_and_verification_status,
    retry_import_failure,
    run_engine_sync,
)
from app.schemes_dir.models import (
    DirectorySource,
    GeoDistrict,
    GeoState,
    GovScheme,
    GovSchemeCategoryLink,
    GovSchemeGeoLink,
    SchemeAsset,
    SchemeBookmark,
    SchemeCategory,
    SchemeImportFailure,
    SchemeImportJob,
    SchemeIssueReport,
    SchemeVersion,
    SchemeView,
)

public_router = APIRouter(prefix="/api/v1/schemes-directory", tags=["Schemes Directory (Public & Member)"])
admin_router = APIRouter(prefix="/api/admin/schemes-directory", tags=["Schemes Directory (Admin)"])


# --------------------------------------------------------------------------- Serializers
def _serialize_asset(a: SchemeAsset) -> dict[str, Any]:
    return {
        "id": a.id,
        "asset_type": a.asset_type,
        "title": a.title,
        "url": f"/api/v1/schemes-directory/assets/{a.id}",
        "original_source_url": a.original_source_url,
        "mime_type": a.mime_type,
        "file_size": a.file_size,
        "sha256_checksum": a.sha256_checksum,
        "source_attribution": a.source_attribution,
        "license_status": a.license_status,
        "is_placeholder": a.is_placeholder,
        "downloaded_at": a.downloaded_at.isoformat() if a.downloaded_at else None,
        "last_checked_at": a.last_checked_at.isoformat() if a.last_checked_at else None,
    }


def _serialize_scheme(sc: GovScheme, *, include_detail: bool = False) -> dict[str, Any]:
    today = dt.date.today()
    is_expired = (sc.verification_status == "expired") or bool(sc.application_deadline and sc.application_deadline < today)
    effective_app_status = "closed" if is_expired else sc.application_status
    days_remaining = (sc.application_deadline - today).days if (sc.application_deadline and not is_expired) else None

    cats = [
        {
            "id": lnk.category.id,
            "slug": lnk.category.slug,
            "name": lnk.category.name,
            "group_code": lnk.category.group_code,
            "parent_id": lnk.category.parent_id,
            "icon_name": lnk.category.icon_name,
            "is_primary": lnk.is_primary,
        }
        for lnk in (sc.category_links or [])
        if lnk.category
    ]
    geos = [
        {
            "state_code": g.state_code,
            "state_name": g.state.name if g.state else g.state_code,
            "district_id": g.district_id,
            "district_name": g.district.name if g.district else None,
        }
        for g in (sc.geo_links or [])
    ]
    logo_asset = next((a for a in (sc.assets or []) if a.asset_type == "logo"), None)
    doc_assets = [_serialize_asset(a) for a in (sc.assets or []) if a.asset_type != "logo"]

    payload: dict[str, Any] = {
        "id": sc.id,
        "engine_record_id": sc.engine_record_id,
        "slug": sc.slug,
        "name": sc.name,
        "alternative_names": sc.alternative_names or [],
        "short_description": sc.short_description,
        "scheme_type": sc.scheme_type,
        "geo_level": sc.geo_level,
        "issuing_ministry": sc.issuing_ministry,
        "issuing_department": sc.issuing_department,
        "implementing_agency": sc.implementing_agency,
        "official_website_url": sc.official_website_url,
        "official_application_url": sc.official_application_url,
        "application_portal": sc.application_portal,
        "official_guidelines_url": sc.official_guidelines_url,
        "application_open_date": sc.application_open_date.isoformat() if sc.application_open_date else None,
        "application_deadline": sc.application_deadline.isoformat() if sc.application_deadline else None,
        "application_status": effective_app_status,
        "is_expired": is_expired,
        "days_remaining": days_remaining,
        "beneficiary_types": sc.beneficiary_types or [],
        "community_eligibility": sc.community_eligibility or [],
        "gender_eligibility": sc.gender_eligibility,
        "income_eligibility": sc.income_eligibility,
        "financial_benefits": sc.financial_benefits,
        "categories": cats,
        "geographies": geos,
        "logo": _serialize_asset(logo_asset) if logo_asset else None,
        "documents_count": len(doc_assets),
        "verification_status": "expired" if is_expired and sc.verification_status not in ("retired", "rejected") else sc.verification_status,
        "is_verified": sc.verification_status in ("verified", "published"),
        "data_confidence": sc.data_confidence,
        "is_featured": sc.is_featured,
        "last_verified_at": sc.last_verified_at.isoformat() if sc.last_verified_at else None,
        "last_crawled_at": sc.last_crawled_at.isoformat() if sc.last_crawled_at else None,
        "updated_at": sc.updated_at.isoformat() if sc.updated_at else None,
        "source_id": sc.source_id,
        "missing_from_last_sync": sc.missing_from_last_sync,
    }
    if include_detail:
        payload.update(
            {
                "detailed_description": sc.detailed_description,
                "objective": sc.objective,
                "notification_url": sc.notification_url,
                "launch_date": sc.launch_date.isoformat() if sc.launch_date else None,
                "age_eligibility": sc.age_eligibility,
                "age_min": sc.age_min,
                "age_max": sc.age_max,
                "income_limit_inr": sc.income_limit_inr,
                "education_eligibility": sc.education_eligibility,
                "business_type_eligibility": sc.business_type_eligibility,
                "enterprise_size": sc.enterprise_size,
                "geographic_eligibility": sc.geographic_eligibility,
                "eligibility_summary": sc.eligibility_summary,
                "subsidy_amount_or_pct": sc.subsidy_amount_or_pct,
                "loan_amount": sc.loan_amount,
                "interest_rate": sc.interest_rate,
                "grant_amount": sc.grant_amount,
                "contribution_margin": sc.contribution_margin,
                "required_documents": sc.required_documents or [],
                "application_process": sc.application_process or [],
                "selection_process": sc.selection_process,
                "contact_info": sc.contact_info or {},
                "faqs": sc.faqs or [],
                "source_urls": sc.source_urls or [],
                "source_published_at": sc.source_published_at.isoformat() if sc.source_published_at else None,
                "created_at": sc.created_at.isoformat() if sc.created_at else None,
                "retired_at": sc.retired_at.isoformat() if sc.retired_at else None,
                "retirement_reason": sc.retirement_reason,
                "duplicate_of_id": sc.duplicate_of_id,
                "assets": [_serialize_asset(a) for a in (sc.assets or [])],
            }
        )
    return payload


def _scheme_query_with_relations():
    return select(GovScheme).options(
        selectinload(GovScheme.category_links).selectinload(GovSchemeCategoryLink.category),
        selectinload(GovScheme.geo_links).selectinload(GovSchemeGeoLink.state),
        selectinload(GovScheme.geo_links).selectinload(GovSchemeGeoLink.district),
        selectinload(GovScheme.assets),
    )


# --------------------------------------------------------------------------- Request Models
class EligibilityCheckRequest(BaseModel):
    state_code: str | None = None
    district_id: str | None = None
    community: str | None = None
    gender: str | None = None
    age: int | None = None
    annual_income_inr: int | None = None
    beneficiary_role: str | None = None
    education_level: str | None = None
    enterprise_type: str | None = None


class IssueReportRequest(BaseModel):
    issue_type: str = Field(..., pattern="^(outdated_deadline|broken_link|incorrect_eligibility|scheme_discontinued|other)$")
    details: str = Field(..., min_length=8, max_length=2000)
    reporter_email: str | None = None


class BookmarkRequest(BaseModel):
    scheme_id: str
    notes: str | None = None
    deadline_alert_opt_in: bool = False


class AdminSchemeCreateUpdate(BaseModel):
    name: str | None = None
    alternative_names: list[str] | None = None
    short_description: str | None = None
    detailed_description: str | None = None
    objective: str | None = None
    scheme_type: str | None = None
    geo_level: str | None = None
    issuing_ministry: str | None = None
    issuing_department: str | None = None
    implementing_agency: str | None = None
    official_website_url: str | None = None
    official_application_url: str | None = None
    application_portal: str | None = None
    official_guidelines_url: str | None = None
    notification_url: str | None = None
    application_open_date: dt.date | None = None
    application_deadline: dt.date | None = None
    application_status: str | None = None
    beneficiary_types: list[str] | None = None
    community_eligibility: list[str] | None = None
    gender_eligibility: str | None = None
    age_eligibility: str | None = None
    age_min: int | None = None
    age_max: int | None = None
    income_eligibility: str | None = None
    income_limit_inr: int | None = None
    education_eligibility: str | None = None
    business_type_eligibility: str | None = None
    enterprise_size: str | None = None
    geographic_eligibility: str | None = None
    eligibility_summary: str | None = None
    financial_benefits: str | None = None
    subsidy_amount_or_pct: str | None = None
    loan_amount: str | None = None
    interest_rate: str | None = None
    grant_amount: str | None = None
    contribution_margin: str | None = None
    required_documents: list[str] | None = None
    application_process: list[str] | None = None
    selection_process: str | None = None
    contact_info: dict[str, Any] | None = None
    faqs: list[dict[str, Any]] | None = None
    source_id: str | None = None
    source_urls: list[str] | None = None
    is_featured: bool | None = None
    category_ids: list[str] | None = None
    state_codes: list[str] | None = None
    district_ids: list[str] | None = None
    change_summary: str | None = None


class AdminTransitionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|publish|verify|reject|mark_outdated|retire|restore|needs_review)$")
    reason: str | None = None


class AdminMergeRequest(BaseModel):
    duplicate_scheme_id: str
    reason: str = "Merged duplicate scheme record"


class AdminCategoryCreateUpdate(BaseModel):
    id: str | None = None
    name: str
    group_code: str = "J"
    parent_id: str | None = None
    description: str | None = None
    icon_name: str = "Layers"
    sort_order: int = 100
    active: bool = True


class AdminSourceCreateUpdate(BaseModel):
    id: str | None = None
    name: str
    authority_name: str
    official_domain: str
    base_url: str
    jurisdiction_level: str = "central"
    state_code: str | None = None
    trust_tier: int = Field(1, ge=1, le=5)
    source_type: str = "official_portal"
    active: bool = True
    notes: str | None = None


class AdminSyncRequest(BaseModel):
    adapter_mode: str = Field("local_engine", pattern="^(local_engine|http_api|mock_api)$")
    sync_mode: str = Field("full", pattern="^(full|incremental|manual)$")
    download_remote_assets: bool = True


class AdminJsonImportRequest(BaseModel):
    records: list[dict[str, Any]]
    download_remote_assets: bool = False


# =========================================================================== PUBLIC & MEMBER ENDPOINTS
@public_router.get("/taxonomy", summary="Get Category Master (A-J), Indian States/UTs, and Telangana/AP Districts")
def get_taxonomy(session: Session = Depends(get_db)):
    cats = session.scalars(
        select(SchemeCategory).where(SchemeCategory.active.is_(True)).order_by(SchemeCategory.sort_order.asc(), SchemeCategory.name.asc())
    ).all()
    states = session.scalars(
        select(GeoState).where(GeoState.active.is_(True)).order_by(GeoState.priority_rank.asc(), GeoState.name.asc())
    ).all()
    districts = session.scalars(
        select(GeoDistrict).where(GeoDistrict.active.is_(True)).order_by(GeoDistrict.state_code.asc(), GeoDistrict.name.asc())
    ).all()

    # Count published schemes per category & state
    cat_counts = dict(
        session.execute(
            select(GovSchemeCategoryLink.category_id, func.count(GovSchemeCategoryLink.scheme_id))
            .join(GovScheme, GovScheme.id == GovSchemeCategoryLink.scheme_id)
            .where(GovScheme.verification_status.in_(["published", "verified"]))
            .group_by(GovSchemeCategoryLink.category_id)
        ).all()
    )
    state_counts = dict(
        session.execute(
            select(GovSchemeGeoLink.state_code, func.count(func.distinct(GovSchemeGeoLink.scheme_id)))
            .join(GovScheme, GovScheme.id == GovSchemeGeoLink.scheme_id)
            .where(GovScheme.verification_status.in_(["published", "verified"]))
            .group_by(GovSchemeGeoLink.state_code)
        ).all()
    )

    parents = [c for c in cats if not c.parent_id]
    children_map: dict[str, list[dict]] = {}
    for c in cats:
        if c.parent_id:
            children_map.setdefault(c.parent_id, []).append(
                {
                    "id": c.id,
                    "slug": c.slug,
                    "name": c.name,
                    "group_code": c.group_code,
                    "count": cat_counts.get(c.id, 0),
                }
            )

    districts_by_state: dict[str, list[dict]] = {}
    for d in districts:
        districts_by_state.setdefault(d.state_code, []).append({"id": d.id, "name": d.name, "state_code": d.state_code})

    return {
        "categories": [
            {
                "id": p.id,
                "slug": p.slug,
                "name": p.name,
                "group_code": p.group_code,
                "description": p.description,
                "icon_name": p.icon_name,
                "count": cat_counts.get(p.id, 0),
                "subcategories": children_map.get(p.id, []),
            }
            for p in parents
        ],
        "states": [
            {
                "code": st.code,
                "name": st.name,
                "kind": st.kind,
                "priority_rank": st.priority_rank,
                "count": state_counts.get(st.code, 0),
                "districts": districts_by_state.get(st.code, []),
            }
            for st in states
        ],
    }


@public_router.get("/schemes", summary="Paginated server-side search & multi-filter Government Schemes Directory")
def list_public_schemes(
    q: str | None = Query(None, description="Search scheme name, department, ministry, benefits, or eligibility"),
    category: list[str] | None = Query(None, description="One or more category IDs or slugs (multi-category filter)"),
    state_code: str | None = Query(None, description="State code (e.g. IN-TG, IN-AP, IN-ALL)"),
    include_national: bool = Query(True, description="Include Central (IN-ALL) schemes when filtering by state"),
    district_id: str | None = Query(None, description="District ID filter"),
    beneficiary: str | None = Query(None, description="Beneficiary filter (women, students, msme, farmers, etc.)"),
    community: str | None = Query(None, description="Community filter (OBC, BC, SC, ST, EBC, Minority, General)"),
    scheme_type: str | None = Query(None, description="Benefit type (subsidy, grant, scholarship, loan, etc.)"),
    application_status: str | None = Query(None, description="open, closing_soon, ongoing, closed"),
    open_only: bool = Query(False, description="Exclude expired and closed schemes"),
    featured_only: bool = Query(False, description="Only featured schemes"),
    include_expired: bool = Query(False, description="Include expired schemes in results"),
    sort: str = Query("featured", pattern="^(featured|latest|deadline|name)$"),
    page: int = Query(1, ge=1),
    limit: int = Query(18, ge=1, le=60),
    session: Session = Depends(get_db),
):
    today = dt.date.today()
    allowed_verif = ["published", "verified"]
    if include_expired and not open_only:
        allowed_verif.append("expired")

    stmt = _scheme_query_with_relations().where(GovScheme.verification_status.in_(allowed_verif))

    if open_only or application_status in ("open", "closing_soon", "ongoing"):
        stmt = stmt.where(
            or_(GovScheme.application_deadline.is_(None), GovScheme.application_deadline >= today),
            GovScheme.verification_status != "expired",
            GovScheme.application_status != "closed",
        )
    if application_status:
        if application_status == "closed":
            stmt = stmt.where(
                or_(GovScheme.application_status == "closed", GovScheme.application_deadline < today)
            )
        elif application_status == "closing_soon":
            stmt = stmt.where(
                GovScheme.application_deadline.is_not(None),
                GovScheme.application_deadline >= today,
                GovScheme.application_deadline <= today + dt.timedelta(days=21),
            )
        elif application_status != "open":
            stmt = stmt.where(GovScheme.application_status == application_status)

    if featured_only:
        stmt = stmt.where(GovScheme.is_featured.is_(True))
    if scheme_type:
        stmt = stmt.where(GovScheme.scheme_type == scheme_type.lower())

    if category:
        # Accept either category IDs or slugs
        cat_rows = session.scalars(
            select(SchemeCategory).where(
                or_(SchemeCategory.id.in_(category), SchemeCategory.slug.in_(category))
            )
        ).all()
        cat_ids = [c.id for c in cat_rows] or category
        subq = select(GovSchemeCategoryLink.scheme_id).where(GovSchemeCategoryLink.category_id.in_(cat_ids))
        stmt = stmt.where(GovScheme.id.in_(subq))

    if state_code:
        codes = [state_code.upper()]
        if include_national and state_code.upper() != "IN-ALL":
            codes.append("IN-ALL")
        geo_subq = select(GovSchemeGeoLink.scheme_id).where(GovSchemeGeoLink.state_code.in_(codes))
        if district_id:
            geo_subq = select(GovSchemeGeoLink.scheme_id).where(
                GovSchemeGeoLink.state_code.in_(codes),
                or_(GovSchemeGeoLink.district_id.is_(None), GovSchemeGeoLink.district_id == district_id),
            )
        stmt = stmt.where(GovScheme.id.in_(geo_subq))
    elif district_id:
        geo_subq = select(GovSchemeGeoLink.scheme_id).where(
            or_(GovSchemeGeoLink.district_id == district_id, GovSchemeGeoLink.state_code == "IN-ALL")
        )
        stmt = stmt.where(GovScheme.id.in_(geo_subq))

    if q:
        kw = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                GovScheme.name.ilike(kw),
                GovScheme.short_description.ilike(kw),
                GovScheme.detailed_description.ilike(kw),
                GovScheme.issuing_ministry.ilike(kw),
                GovScheme.issuing_department.ilike(kw),
                GovScheme.financial_benefits.ilike(kw),
                GovScheme.eligibility_summary.ilike(kw),
            )
        )

    all_matching = session.scalars(stmt).all()

    # In-memory JSON list filters for SQLite portability (beneficiary, community)
    if beneficiary:
        b_low = beneficiary.strip().lower()
        all_matching = [
            s for s in all_matching
            if any(b_low in str(x).lower() for x in (s.beneficiary_types or []))
            or b_low in (s.name or "").lower()
            or b_low in (s.short_description or "").lower()
        ]
    if community:
        c_low = community.strip().lower()
        all_matching = [
            s for s in all_matching
            if any(c_low in str(x).lower() for x in (s.community_eligibility or []))
            or (c_low in ("obc", "bc") and any("bc" in str(x).lower() or "obc" in str(x).lower() for x in (s.community_eligibility or [])))
            or c_low in (s.eligibility_summary or "").lower()
        ]

    # Deterministic sorting: active always ahead of expired
    def _sort_key(s: GovScheme):
        is_exp = (s.verification_status == "expired") or bool(s.application_deadline and s.application_deadline < today)
        if sort == "name":
            return (1 if is_exp else 0, (s.name or "").lower())
        if sort == "deadline":
            return (1 if is_exp else 0, s.application_deadline or dt.date(2099, 12, 31))
        if sort == "latest":
            return (1 if is_exp else 0, -(s.updated_at.timestamp() if s.updated_at else 0))
        # featured default
        return (1 if is_exp else 0, 0 if s.is_featured else 1, -(s.updated_at.timestamp() if s.updated_at else 0))

    all_matching.sort(key=_sort_key)
    total = len(all_matching)
    offset = (page - 1) * limit
    page_items = all_matching[offset : offset + limit]

    return {
        "items": [_serialize_scheme(s, include_detail=False) for s in page_items],
        "total": total,
        "page": page,
        "limit": limit,
        "has_more": (offset + len(page_items)) < total,
    }


@public_router.get("/schemes/{slug}", summary="Permanent scheme detail page with cached local assets and similar schemes")
def get_public_scheme_detail(slug: str, session: Session = Depends(get_db)):
    sc = session.scalars(
        _scheme_query_with_relations().where(or_(GovScheme.slug == slug, GovScheme.id == slug))
    ).first()
    if not sc or sc.verification_status in ("rejected",):
        raise HTTPException(status_code=404, detail="Government scheme not found")

    # Find up to 4 similar schemes sharing primary category
    cat_ids = [c.category_id for c in (sc.category_links or [])]
    similar: list[GovScheme] = []
    if cat_ids:
        sim_subq = select(GovSchemeCategoryLink.scheme_id).where(GovSchemeCategoryLink.category_id.in_(cat_ids))
        similar = session.scalars(
            _scheme_query_with_relations()
            .where(
                GovScheme.id.in_(sim_subq),
                GovScheme.id != sc.id,
                GovScheme.verification_status.in_(["published", "verified"]),
            )
            .limit(4)
        ).all()

    data = _serialize_scheme(sc, include_detail=True)
    data["similar_schemes"] = [_serialize_scheme(s, include_detail=False) for s in similar]
    if sc.source_id:
        src = session.get(DirectorySource, sc.source_id)
        if src:
            data["source_info"] = {
                "id": src.id,
                "name": src.name,
                "authority_name": src.authority_name,
                "official_domain": src.official_domain,
                "trust_tier": src.trust_tier,
                "source_type": src.source_type,
            }
    return data


@public_router.post("/schemes/{slug}/check-eligibility", summary="Deterministic informational eligibility check")
def check_scheme_eligibility(slug: str, req: EligibilityCheckRequest, session: Session = Depends(get_db)):
    sc = session.scalars(
        _scheme_query_with_relations().where(or_(GovScheme.slug == slug, GovScheme.id == slug))
    ).first()
    if not sc:
        raise HTTPException(status_code=404, detail="Government scheme not found")
    return evaluate_scheme_eligibility(sc, req.model_dump())


@public_router.post("/schemes/{slug}/report", summary="Report outdated or incorrect scheme information")
def report_scheme_issue(slug: str, req: IssueReportRequest, session: Session = Depends(get_db)):
    sc = session.scalars(select(GovScheme).where(or_(GovScheme.slug == slug, GovScheme.id == slug))).first()
    if not sc:
        raise HTTPException(status_code=404, detail="Government scheme not found")

    report = SchemeIssueReport(
        id=new_id(),
        scheme_id=sc.id,
        reporter_email=sanitize_text(req.reporter_email) or None,
        issue_type=req.issue_type,
        details=sanitize_text(req.details),
        status="open",
    )
    session.add(report)
    session.commit()
    return {"id": report.id, "status": "received", "message": "Thank you. Your report has been queued for BECCI reviewer verification."}


@public_router.get("/assets/{asset_id}", summary="Serve permanently cached official PDF or emblem from local storage")
def download_scheme_asset(asset_id: str, session: Session = Depends(get_db)):
    asset = session.get(SchemeAsset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    path = resolve_asset_file_path(asset)
    if not path:
        raise HTTPException(status_code=404, detail="Stored asset file missing on disk")
    return FileResponse(
        path=path,
        media_type=asset.mime_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Asset-Checksum": asset.sha256_checksum,
        },
    )


# --------------------------------------------------------------------------- Member-Authenticated Endpoints
@public_router.get("/bookmarks", summary="List member's bookmarked schemes")
def list_member_bookmarks(
    member: Annotated[MemberAccount, Depends(get_current_member)],
    session: Session = Depends(get_db),
):
    bms = session.scalars(
        select(SchemeBookmark).where(SchemeBookmark.member_id == member.id).order_by(SchemeBookmark.created_at.desc())
    ).all()
    ids = [b.scheme_id for b in bms]
    if not ids:
        return {"items": []}
    schemes = {
        s.id: s for s in session.scalars(_scheme_query_with_relations().where(GovScheme.id.in_(ids))).all()
    }
    return {
        "items": [
            {
                "bookmark_id": b.id,
                "notes": b.notes,
                "deadline_alert_opt_in": b.deadline_alert_opt_in,
                "saved_at": b.created_at.isoformat(),
                "scheme": _serialize_scheme(schemes[b.scheme_id]),
            }
            for b in bms
            if b.scheme_id in schemes
        ]
    }


@public_router.post("/bookmarks", summary="Save / bookmark a scheme for a member")
def save_member_bookmark(
    req: BookmarkRequest,
    member: Annotated[MemberAccount, Depends(get_current_member)],
    session: Session = Depends(get_db),
):
    sc = session.get(GovScheme, req.scheme_id)
    if not sc:
        raise HTTPException(status_code=404, detail="Scheme not found")
    existing = session.scalars(
        select(SchemeBookmark).where(SchemeBookmark.member_id == member.id, SchemeBookmark.scheme_id == sc.id)
    ).first()
    if existing:
        existing.notes = sanitize_text(req.notes) or existing.notes
        existing.deadline_alert_opt_in = req.deadline_alert_opt_in
        session.commit()
        return {"status": "updated", "bookmark_id": existing.id}
    bm = SchemeBookmark(
        member_id=member.id,
        scheme_id=sc.id,
        notes=sanitize_text(req.notes) or None,
        deadline_alert_opt_in=req.deadline_alert_opt_in,
    )
    session.add(bm)
    session.commit()
    return {"status": "saved", "bookmark_id": bm.id}


@public_router.delete("/bookmarks/{scheme_id}", summary="Remove a bookmarked scheme")
def delete_member_bookmark(
    scheme_id: str,
    member: Annotated[MemberAccount, Depends(get_current_member)],
    session: Session = Depends(get_db),
):
    bm = session.scalars(
        select(SchemeBookmark).where(SchemeBookmark.member_id == member.id, SchemeBookmark.scheme_id == scheme_id)
    ).first()
    if bm:
        session.delete(bm)
        session.commit()
    return {"status": "removed"}


@public_router.post("/recent-views/{scheme_id}", summary="Record member scheme view")
def record_member_view(
    scheme_id: str,
    member: Annotated[MemberAccount, Depends(get_current_member)],
    session: Session = Depends(get_db),
):
    if not session.get(GovScheme, scheme_id):
        raise HTTPException(status_code=404, detail="Scheme not found")
    session.add(SchemeView(member_id=member.id, scheme_id=scheme_id))
    session.commit()
    return {"status": "recorded"}


@public_router.get("/recent-views", summary="List member's recently viewed schemes")
def list_member_recent_views(
    member: Annotated[MemberAccount, Depends(get_current_member)],
    session: Session = Depends(get_db),
):
    views = session.scalars(
        select(SchemeView).where(SchemeView.member_id == member.id).order_by(SchemeView.viewed_at.desc()).limit(25)
    ).all()
    seen: list[str] = []
    for v in views:
        if v.scheme_id not in seen:
            seen.append(v.scheme_id)
        if len(seen) >= 10:
            break
    if not seen:
        return {"items": []}
    schemes = {s.id: s for s in session.scalars(_scheme_query_with_relations().where(GovScheme.id.in_(seen))).all()}
    return {"items": [_serialize_scheme(schemes[sid]) for sid in seen if sid in schemes]}


@public_router.get("/recommended", summary="Profile-matched scheme recommendations with explainable reasons")
def get_recommended_schemes(
    member: Annotated[MemberAccount, Depends(get_current_member)],
    session: Session = Depends(get_db),
):
    profile = session.scalars(select(BusinessProfile).where(BusinessProfile.member_id == member.id)).first()
    today = dt.date.today()
    active_schemes = session.scalars(
        _scheme_query_with_relations().where(
            GovScheme.verification_status.in_(["published", "verified"]),
            or_(GovScheme.application_deadline.is_(None), GovScheme.application_deadline >= today),
        )
    ).all()

    state_map = {"telangana": "IN-TG", "andhra pradesh": "IN-AP"}
    p_dict: dict[str, Any] = {}
    if profile:
        p_dict["state_code"] = state_map.get((profile.state or "").strip().lower(), "")
        p_dict["beneficiary_role"] = "msme" if profile.msme_registered else "entrepreneurs"
        if getattr(profile, "social_category", None):
            p_dict["community"] = profile.social_category

    recs = []
    for sc in active_schemes:
        eval_res = evaluate_scheme_eligibility(sc, p_dict)
        if eval_res["result"] in ("likely_eligible", "potentially_eligible"):
            recs.append(
                {
                    "scheme": _serialize_scheme(sc),
                    "eligibility_result": eval_res["result"],
                    "eligibility_label": eval_res["label"],
                    "reasons": [r["explanation"] for r in eval_res["reasons"] if r["status"] == "met"][:3],
                }
            )
    recs.sort(key=lambda r: (0 if r["eligibility_result"] == "likely_eligible" else 1, 0 if r["scheme"]["is_featured"] else 1))
    return {"items": recs[:12], "disclaimer": DISCLAIMER}


# =========================================================================== ADMIN RBAC ENDPOINTS
@admin_router.get("/overview", summary="Administrative overview counts across states, categories, sources, quality, and sync")
def admin_overview(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    today = dt.date.today()
    schemes = session.scalars(_scheme_query_with_relations()).all()
    status_counts: dict[str, int] = {}
    state_counts: dict[str, int] = {}
    cat_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    upcoming_deadlines = 0
    incomplete_count = 0
    duplicate_candidates = 0

    for sc in schemes:
        is_exp = sc.verification_status == "expired" or bool(sc.application_deadline and sc.application_deadline < today)
        eff_verif = "expired" if is_exp and sc.verification_status not in ("retired", "rejected") else sc.verification_status
        status_counts[eff_verif] = status_counts.get(eff_verif, 0) + 1

        if sc.application_deadline and today <= sc.application_deadline <= today + dt.timedelta(days=30):
            upcoming_deadlines += 1
        if not sc.official_application_url or not sc.eligibility_summary:
            incomplete_count += 1
        if sc.duplicate_of_id or sc.missing_from_last_sync:
            duplicate_candidates += 1

        for g in sc.geo_links:
            lbl = g.state.name if g.state else g.state_code
            state_counts[lbl] = state_counts.get(lbl, 0) + 1
        for c in sc.category_links:
            lbl = c.category.name if c.category else c.category_id
            cat_counts[lbl] = cat_counts.get(lbl, 0) + 1
        src_key = sc.source_id or "unassigned"
        source_counts[src_key] = source_counts.get(src_key, 0) + 1

    total_assets = session.scalar(select(func.count(SchemeAsset.id))) or 0
    pdf_assets = session.scalar(select(func.count(SchemeAsset.id)).where(SchemeAsset.mime_type == "application/pdf")) or 0
    total_bytes = session.scalar(select(func.coalesce(func.sum(SchemeAsset.file_size), 0))) or 0
    failed_imports = session.scalar(select(func.count(SchemeImportFailure.id)).where(SchemeImportFailure.resolved.is_(False))) or 0
    open_issues = session.scalar(select(func.count(SchemeIssueReport.id)).where(SchemeIssueReport.status == "open")) or 0

    s = get_settings()
    return {
        "total_schemes": len(schemes),
        "by_verification_status": status_counts,
        "by_state": state_counts,
        "by_category": cat_counts,
        "by_source": source_counts,
        "upcoming_deadlines_30d": upcoming_deadlines,
        "incomplete_records": incomplete_count,
        "duplicate_or_reconcile_candidates": duplicate_candidates,
        "failed_imports_unresolved": failed_imports,
        "open_issue_reports": open_issues,
        "assets": {
            "total_assets": total_assets,
            "cached_pdfs": pdf_assets,
            "total_bytes": total_bytes,
        },
        "engine_config": {
            "sync_enabled": bool(s.becci_engine_sync_enabled),
            "remote_api_configured": bool(s.becci_engine_api_base_url),
            "api_key_configured": bool(s.becci_engine_api_key),
        },
    }


@admin_router.get("/schemes", summary="List all schemes (all statuses) for admin review & management")
def admin_list_schemes(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    q: str | None = None,
    verification_status: str | None = None,
    state_code: str | None = None,
    category_id: str | None = None,
    incomplete_only: bool = False,
    page: int = Query(1, ge=1),
    limit: int = Query(30, ge=1, le=100),
    session: Session = Depends(get_db),
):
    stmt = _scheme_query_with_relations()
    if verification_status:
        stmt = stmt.where(GovScheme.verification_status == verification_status)
    if state_code:
        stmt = stmt.where(GovScheme.id.in_(select(GovSchemeGeoLink.scheme_id).where(GovSchemeGeoLink.state_code == state_code.upper())))
    if category_id:
        stmt = stmt.where(GovScheme.id.in_(select(GovSchemeCategoryLink.scheme_id).where(GovSchemeCategoryLink.category_id == category_id)))
    if incomplete_only:
        stmt = stmt.where(or_(GovScheme.official_application_url.is_(None), GovScheme.eligibility_summary.is_(None)))
    if q:
        kw = f"%{q.strip()}%"
        stmt = stmt.where(or_(GovScheme.name.ilike(kw), GovScheme.issuing_department.ilike(kw), GovScheme.slug.ilike(kw)))

    stmt = stmt.order_by(GovScheme.updated_at.desc())
    all_rows = session.scalars(stmt).all()
    offset = (page - 1) * limit
    return {
        "items": [_serialize_scheme(s, include_detail=False) for s in all_rows[offset : offset + limit]],
        "total": len(all_rows),
        "page": page,
        "limit": limit,
        "has_more": (offset + limit) < len(all_rows),
    }


@admin_router.get("/schemes/{scheme_id}", summary="Inspect full scheme details, assets, and version history")
def admin_get_scheme(
    scheme_id: str,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    sc = session.scalars(
        _scheme_query_with_relations().where(or_(GovScheme.id == scheme_id, GovScheme.slug == scheme_id))
    ).first()
    if not sc:
        raise HTTPException(status_code=404, detail="Scheme not found")
    data = _serialize_scheme(sc, include_detail=True)
    versions = session.scalars(
        select(SchemeVersion).where(SchemeVersion.scheme_id == sc.id).order_by(SchemeVersion.version_number.desc())
    ).all()
    data["versions"] = [
        {
            "version_number": v.version_number,
            "actor": v.actor,
            "change_summary": v.change_summary,
            "changed_fields": v.changed_fields,
            "snapshot": v.snapshot,
            "created_at": v.created_at.isoformat(),
        }
        for v in versions
    ]
    return data


@admin_router.post("/schemes", status_code=201, summary="Create a new permanent government scheme record")
def admin_create_scheme(
    req: AdminSchemeCreateUpdate,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.REVIEWER))],
    session: Session = Depends(get_db),
):
    if not req.name or len(req.name.strip()) < 4:
        raise HTTPException(status_code=400, detail="Valid scheme name is required")

    name = sanitize_text(req.name)
    dept = sanitize_text(req.issuing_department) or sanitize_text(req.issuing_ministry) or "Government Department"
    app_status, verif_status = compute_application_and_verification_status(
        req.application_deadline, req.application_status, "needs_review", trust_tier=1
    )
    sc = GovScheme(
        id=new_id(),
        slug=_unique_slug(session, name),
        name=name,
        alternative_names=req.alternative_names or [],
        short_description=sanitize_text(req.short_description) or f"Official scheme by {dept}.",
        detailed_description=sanitize_text(req.detailed_description) or sanitize_text(req.short_description),
        objective=sanitize_text(req.objective) or None,
        scheme_type=req.scheme_type or "subsidy",
        geo_level=req.geo_level or "national",
        issuing_ministry=sanitize_text(req.issuing_ministry) or None,
        issuing_department=dept,
        implementing_agency=sanitize_text(req.implementing_agency) or dept,
        official_website_url=sanitize_url(req.official_website_url),
        official_application_url=sanitize_url(req.official_application_url),
        application_portal=sanitize_text(req.application_portal) or None,
        official_guidelines_url=sanitize_url(req.official_guidelines_url),
        notification_url=sanitize_url(req.notification_url),
        application_open_date=req.application_open_date,
        application_deadline=req.application_deadline,
        application_status=app_status,
        beneficiary_types=req.beneficiary_types or [],
        community_eligibility=req.community_eligibility or [],
        gender_eligibility=req.gender_eligibility or "All",
        age_eligibility=sanitize_text(req.age_eligibility) or None,
        age_min=req.age_min,
        age_max=req.age_max,
        income_eligibility=sanitize_text(req.income_eligibility) or None,
        income_limit_inr=req.income_limit_inr,
        education_eligibility=sanitize_text(req.education_eligibility) or None,
        business_type_eligibility=sanitize_text(req.business_type_eligibility) or None,
        enterprise_size=sanitize_text(req.enterprise_size) or None,
        geographic_eligibility=sanitize_text(req.geographic_eligibility) or None,
        eligibility_summary=sanitize_text(req.eligibility_summary) or None,
        financial_benefits=sanitize_text(req.financial_benefits) or None,
        subsidy_amount_or_pct=sanitize_text(req.subsidy_amount_or_pct) or None,
        loan_amount=sanitize_text(req.loan_amount) or None,
        interest_rate=sanitize_text(req.interest_rate) or None,
        grant_amount=sanitize_text(req.grant_amount) or None,
        contribution_margin=sanitize_text(req.contribution_margin) or None,
        required_documents=req.required_documents or [],
        application_process=req.application_process or [],
        selection_process=sanitize_text(req.selection_process) or None,
        contact_info=req.contact_info or {},
        faqs=req.faqs or [],
        source_id=req.source_id,
        source_urls=[u for u in (sanitize_url(x) for x in (req.source_urls or [])) if u],
        is_featured=bool(req.is_featured),
        verification_status=verif_status,
        content_fingerprint=_fingerprint(name, dept, str(req.application_deadline or ""), req.financial_benefits),
    )
    session.add(sc)
    session.flush()

    for idx, cid in enumerate(req.category_ids or ["cat-other"]):
        if session.get(SchemeCategory, cid):
            session.add(GovSchemeCategoryLink(scheme_id=sc.id, category_id=cid, is_primary=(idx == 0)))
    for scode in (req.state_codes or ["IN-ALL"]):
        if session.get(GeoState, scode):
            if req.district_ids:
                for did in req.district_ids:
                    if session.get(GeoDistrict, did):
                        session.add(GovSchemeGeoLink(scheme_id=sc.id, state_code=scode, district_id=did))
            else:
                session.add(GovSchemeGeoLink(scheme_id=sc.id, state_code=scode, district_id=None))

    ensure_scheme_emblem(session, sc.id, dept, (req.state_codes or ["IN-ALL"])[0])
    session.add(
        SchemeVersion(
            scheme_id=sc.id,
            version_number=1,
            actor=f"admin:{current_admin.username}",
            change_summary=req.change_summary or "Created manually by BECCI administrator",
            changed_fields=["created"],
            snapshot=_snapshot_scheme(sc),
        )
    )
    session.add(
        AuditLog(
            actor=f"admin:{current_admin.username}",
            action="create_gov_scheme",
            target_type="gov_scheme",
            target_id=sc.id,
            detail={"name": sc.name, "slug": sc.slug},
        )
    )
    session.commit()
    return _serialize_scheme(
        session.scalars(_scheme_query_with_relations().where(GovScheme.id == sc.id)).first(),
        include_detail=True,
    )


@admin_router.patch("/schemes/{scheme_id}", summary="Edit scheme details, categories, or states with version history")
def admin_update_scheme(
    scheme_id: str,
    req: AdminSchemeCreateUpdate,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.REVIEWER))],
    session: Session = Depends(get_db),
):
    sc = session.scalars(_scheme_query_with_relations().where(GovScheme.id == scheme_id)).first()
    if not sc:
        raise HTTPException(status_code=404, detail="Scheme not found")

    data = req.model_dump(exclude_unset=True)
    change_summary = data.pop("change_summary", None)
    cat_ids = data.pop("category_ids", None)
    state_codes = data.pop("state_codes", None)
    district_ids = data.pop("district_ids", None)

    changed: list[str] = []
    url_fields = {"official_website_url", "official_application_url", "official_guidelines_url", "notification_url"}
    for field, val in data.items():
        if field in url_fields:
            val = sanitize_url(val)
        elif isinstance(val, str):
            val = sanitize_text(val)
        if getattr(sc, field) != val:
            setattr(sc, field, val)
            changed.append(field)

    if cat_ids is not None:
        session.query(GovSchemeCategoryLink).filter(GovSchemeCategoryLink.scheme_id == sc.id).delete()
        for idx, cid in enumerate(cat_ids):
            if session.get(SchemeCategory, cid):
                session.add(GovSchemeCategoryLink(scheme_id=sc.id, category_id=cid, is_primary=(idx == 0)))
        changed.append("categories")

    if state_codes is not None:
        session.query(GovSchemeGeoLink).filter(GovSchemeGeoLink.scheme_id == sc.id).delete()
        for scode in state_codes:
            if session.get(GeoState, scode):
                if district_ids:
                    for did in district_ids:
                        if session.get(GeoDistrict, did):
                            session.add(GovSchemeGeoLink(scheme_id=sc.id, state_code=scode, district_id=did))
                else:
                    session.add(GovSchemeGeoLink(scheme_id=sc.id, state_code=scode, district_id=None))
        changed.append("geographies")

    if changed:
        sc.updated_at = utcnow()
        sc.content_fingerprint = _fingerprint(sc.name, sc.issuing_department or "", str(sc.application_deadline or ""), sc.financial_benefits)
        next_ver = (session.scalar(select(func.max(SchemeVersion.version_number)).where(SchemeVersion.scheme_id == sc.id)) or 0) + 1
        session.add(
            SchemeVersion(
                scheme_id=sc.id,
                version_number=next_ver,
                actor=f"admin:{current_admin.username}",
                change_summary=change_summary or f"Edited fields: {', '.join(changed[:8])}",
                changed_fields=changed,
                snapshot=_snapshot_scheme(sc),
            )
        )
        session.add(
            AuditLog(
                actor=f"admin:{current_admin.username}",
                action="update_gov_scheme",
                target_type="gov_scheme",
                target_id=sc.id,
                detail={"changed_fields": changed},
            )
        )
        session.commit()

    return _serialize_scheme(
        session.scalars(_scheme_query_with_relations().where(GovScheme.id == sc.id)).first(),
        include_detail=True,
    )


@admin_router.post("/schemes/{scheme_id}/transition", summary="Approve, publish, verify, reject, retire, or restore a scheme")
def admin_transition_scheme(
    scheme_id: str,
    req: AdminTransitionRequest,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.REVIEWER))],
    session: Session = Depends(get_db),
):
    sc = session.scalars(_scheme_query_with_relations().where(GovScheme.id == scheme_id)).first()
    if not sc:
        raise HTTPException(status_code=404, detail="Scheme not found")

    action_map = {
        "approve": "verified",
        "verify": "verified",
        "publish": "published",
        "reject": "rejected",
        "mark_outdated": "update_required",
        "retire": "retired",
        "restore": "published",
        "needs_review": "needs_review",
    }
    new_status = action_map[req.action]
    old_status = sc.verification_status
    sc.verification_status = new_status
    if new_status in ("verified", "published"):
        sc.last_verified_at = utcnow()
        sc.retired_at = None
        sc.retirement_reason = None
    elif new_status == "retired":
        sc.retired_at = utcnow()
        sc.retirement_reason = sanitize_text(req.reason) or "Retired by BECCI administrator"

    sc.updated_at = utcnow()
    next_ver = (session.scalar(select(func.max(SchemeVersion.version_number)).where(SchemeVersion.scheme_id == sc.id)) or 0) + 1
    session.add(
        SchemeVersion(
            scheme_id=sc.id,
            version_number=next_ver,
            actor=f"admin:{current_admin.username}",
            change_summary=f"Status transition: {old_status} -> {new_status}" + (f" ({req.reason})" if req.reason else ""),
            changed_fields=["verification_status"],
            snapshot=_snapshot_scheme(sc),
        )
    )
    session.add(
        AuditLog(
            actor=f"admin:{current_admin.username}",
            action=f"scheme_{req.action}",
            target_type="gov_scheme",
            target_id=sc.id,
            detail={"from": old_status, "to": new_status, "reason": req.reason},
        )
    )
    session.commit()
    return _serialize_scheme(sc, include_detail=True)


@admin_router.post("/schemes/{scheme_id}/merge", summary="Merge a duplicate scheme into this canonical record")
def admin_merge_duplicate(
    scheme_id: str,
    req: AdminMergeRequest,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.ADMIN))],
    session: Session = Depends(get_db),
):
    primary = session.get(GovScheme, scheme_id)
    dup = session.get(GovScheme, req.duplicate_scheme_id)
    if not primary or not dup or primary.id == dup.id:
        raise HTTPException(status_code=400, detail="Valid distinct primary and duplicate scheme IDs are required")

    urls = list(primary.source_urls or [])
    for u in (dup.source_urls or []):
        if u not in urls:
            urls.append(u)
    primary.source_urls = urls
    dup.duplicate_of_id = primary.id
    dup.verification_status = "retired"
    dup.retired_at = utcnow()
    dup.retirement_reason = f"Merged into canonical scheme {primary.id}: {sanitize_text(req.reason)}"

    session.add(
        AuditLog(
            actor=f"admin:{current_admin.username}",
            action="merge_duplicate_scheme",
            target_type="gov_scheme",
            target_id=primary.id,
            detail={"duplicate_scheme_id": dup.id, "reason": req.reason},
        )
    )
    session.commit()
    return {"status": "merged", "primary_id": primary.id, "retired_duplicate_id": dup.id}


@admin_router.post("/schemes/{scheme_id}/assets", summary="Upload permanent scheme PDF or official emblem")
async def admin_upload_scheme_asset(
    scheme_id: str,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.REVIEWER))],
    file: UploadFile = File(...),
    asset_type: str = Form("guideline_pdf"),
    title: str = Form("Official Scheme Document"),
    source_attribution: str = Form("Uploaded by BECCI Administrator"),
    session: Session = Depends(get_db),
):
    sc = session.get(GovScheme, scheme_id)
    if not sc:
        raise HTTPException(status_code=404, detail="Scheme not found")

    content = await file.read()
    if len(content) > MAX_ASSET_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 15 MB limit")

    mime = (file.content_type or "").split(";")[0].strip().lower()
    if mime not in ALLOWED_MIME_TYPES:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {mime}. Allowed: PDF, PNG, JPEG, WEBP, SVG")

    try:
        asset = store_asset_bytes(
            session,
            scheme_id=sc.id,
            asset_type=asset_type,
            title=title or file.filename or "Document",
            data=content,
            mime_type=mime,
            source_attribution=source_attribution,
            license_status="admin_verified_upload",
            is_placeholder=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    session.add(
        AuditLog(
            actor=f"admin:{current_admin.username}",
            action="upload_scheme_asset",
            target_type="scheme_asset",
            target_id=asset.id,
            detail={"scheme_id": sc.id, "asset_type": asset_type, "mime_type": mime, "size": len(content)},
        )
    )
    session.commit()
    return _serialize_asset(asset)


# --------------------------------------------------------------------------- Category Master Admin CRUD
@admin_router.get("/categories", summary="List all categories and subcategories")
def admin_list_categories(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    rows = session.scalars(select(SchemeCategory).order_by(SchemeCategory.group_code.asc(), SchemeCategory.sort_order.asc())).all()
    return {
        "items": [
            {
                "id": c.id,
                "slug": c.slug,
                "name": c.name,
                "group_code": c.group_code,
                "parent_id": c.parent_id,
                "description": c.description,
                "icon_name": c.icon_name,
                "sort_order": c.sort_order,
                "active": c.active,
            }
            for c in rows
        ]
    }


@admin_router.post("/categories", status_code=201, summary="Create or update a category without code deployment")
def admin_upsert_category(
    req: AdminCategoryCreateUpdate,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.ADMIN))],
    session: Session = Depends(get_db),
):
    slug = re.sub(r"[^a-z0-9]+", "-", req.name.lower()).strip("-")[:90]
    cid = req.id or f"cat-{req.group_code.lower()}-{slug}"[:64]
    existing = session.get(SchemeCategory, cid)
    if existing:
        existing.name = sanitize_text(req.name)
        existing.group_code = req.group_code.upper()[:8]
        existing.parent_id = req.parent_id
        existing.description = sanitize_text(req.description) or None
        existing.icon_name = req.icon_name
        existing.sort_order = req.sort_order
        existing.active = req.active
    else:
        existing = SchemeCategory(
            id=cid,
            slug=f"{req.group_code.lower()}-{slug}"[:96],
            name=sanitize_text(req.name),
            group_code=req.group_code.upper()[:8],
            parent_id=req.parent_id,
            description=sanitize_text(req.description) or None,
            icon_name=req.icon_name,
            sort_order=req.sort_order,
            active=req.active,
        )
        session.add(existing)
    session.add(
        AuditLog(
            actor=f"admin:{current_admin.username}",
            action="upsert_scheme_category",
            target_type="scheme_category",
            target_id=cid,
            detail={"name": existing.name, "active": existing.active},
        )
    )
    session.commit()
    return {"id": existing.id, "slug": existing.slug, "name": existing.name, "active": existing.active}


# --------------------------------------------------------------------------- Source Trust Registry Admin CRUD
@admin_router.get("/sources", summary="List all official directory sources and trust tiers")
def admin_list_sources(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    rows = session.scalars(select(DirectorySource).order_by(DirectorySource.trust_tier.asc(), DirectorySource.name.asc())).all()
    counts = dict(
        session.execute(select(GovScheme.source_id, func.count(GovScheme.id)).group_by(GovScheme.source_id)).all()
    )
    return {
        "items": [
            {
                "id": s.id,
                "name": s.name,
                "authority_name": s.authority_name,
                "official_domain": s.official_domain,
                "base_url": s.base_url,
                "jurisdiction_level": s.jurisdiction_level,
                "state_code": s.state_code,
                "trust_tier": s.trust_tier,
                "source_type": s.source_type,
                "active": s.active,
                "notes": s.notes,
                "last_synced_at": s.last_synced_at.isoformat() if s.last_synced_at else None,
                "scheme_count": counts.get(s.id, 0),
            }
            for s in rows
        ]
    }


@admin_router.post("/sources", status_code=201, summary="Add or update an official scheme source")
def admin_upsert_source(
    req: AdminSourceCreateUpdate,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.ADMIN))],
    session: Session = Depends(get_db),
):
    sid = req.id or ("src-" + re.sub(r"[^a-z0-9]+", "-", req.name.lower()).strip("-")[:56])
    existing = session.get(DirectorySource, sid)
    safe_base = sanitize_url(req.base_url)
    if not safe_base:
        raise HTTPException(status_code=400, detail="Valid http/https base_url is required")

    if existing:
        existing.name = sanitize_text(req.name)
        existing.authority_name = sanitize_text(req.authority_name)
        existing.official_domain = req.official_domain.strip().lower()
        existing.base_url = safe_base
        existing.jurisdiction_level = req.jurisdiction_level
        existing.state_code = req.state_code
        existing.trust_tier = req.trust_tier
        existing.source_type = req.source_type
        existing.active = req.active
        existing.notes = sanitize_text(req.notes) or None
    else:
        existing = DirectorySource(
            id=sid,
            name=sanitize_text(req.name),
            authority_name=sanitize_text(req.authority_name),
            official_domain=req.official_domain.strip().lower(),
            base_url=safe_base,
            jurisdiction_level=req.jurisdiction_level,
            state_code=req.state_code,
            trust_tier=req.trust_tier,
            source_type=req.source_type,
            active=req.active,
            notes=sanitize_text(req.notes) or None,
        )
        session.add(existing)
    session.add(
        AuditLog(
            actor=f"admin:{current_admin.username}",
            action="upsert_scheme_source",
            target_type="scheme_source",
            target_id=sid,
            detail={"name": existing.name, "trust_tier": existing.trust_tier},
        )
    )
    session.commit()
    return {"id": existing.id, "name": existing.name, "trust_tier": existing.trust_tier}


# --------------------------------------------------------------------------- Engine Sync & Import Monitoring
@admin_router.post("/imports/sync", summary="Trigger idempotent synchronisation from BECCI Engine")
def admin_trigger_sync(
    req: AdminSyncRequest,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.ADMIN))],
    session: Session = Depends(get_db),
):
    job = run_engine_sync(
        session,
        adapter_mode=req.adapter_mode,
        sync_mode=req.sync_mode,
        triggered_by=f"admin:{current_admin.username}",
        download_remote_assets=req.download_remote_assets,
    )
    return {
        "id": job.id,
        "adapter_mode": job.adapter_mode,
        "sync_mode": job.sync_mode,
        "status": job.status,
        "records_fetched": job.records_fetched,
        "records_created": job.records_created,
        "records_updated": job.records_updated,
        "records_unchanged": job.records_unchanged,
        "records_duplicates": job.records_duplicates,
        "records_failed": job.records_failed,
        "assets_cached": job.assets_cached,
        "error_message": job.error_message,
        "started_at": job.started_at.isoformat(),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


@admin_router.post("/imports/json", summary="Import approved BECCI Engine JSON export")
def admin_import_json(
    req: AdminJsonImportRequest,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.ADMIN))],
    session: Session = Depends(get_db),
):
    job = run_engine_sync(
        session,
        adapter_mode="export_json",
        sync_mode="manual",
        triggered_by=f"admin:{current_admin.username}",
        download_remote_assets=req.download_remote_assets,
        custom_records=req.records,
    )
    return {
        "id": job.id,
        "status": job.status,
        "records_fetched": job.records_fetched,
        "records_created": job.records_created,
        "records_updated": job.records_updated,
        "records_duplicates": job.records_duplicates,
        "records_failed": job.records_failed,
        "assets_cached": job.assets_cached,
    }


@admin_router.get("/imports", summary="List Engine import jobs and failed records")
def admin_list_imports(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    jobs = session.scalars(select(SchemeImportJob).order_by(SchemeImportJob.started_at.desc()).limit(30)).all()
    failures = session.scalars(
        select(SchemeImportFailure).order_by(SchemeImportFailure.resolved.asc(), SchemeImportFailure.created_at.desc()).limit(50)
    ).all()
    return {
        "jobs": [
            {
                "id": j.id,
                "adapter_mode": j.adapter_mode,
                "sync_mode": j.sync_mode,
                "triggered_by": j.triggered_by,
                "status": j.status,
                "records_fetched": j.records_fetched,
                "records_created": j.records_created,
                "records_updated": j.records_updated,
                "records_unchanged": j.records_unchanged,
                "records_duplicates": j.records_duplicates,
                "records_failed": j.records_failed,
                "assets_cached": j.assets_cached,
                "error_message": j.error_message,
                "started_at": j.started_at.isoformat(),
                "finished_at": j.finished_at.isoformat() if j.finished_at else None,
            }
            for j in jobs
        ],
        "failures": [
            {
                "id": f.id,
                "job_id": f.job_id,
                "engine_record_id": f.engine_record_id,
                "error_message": f.error_message,
                "retry_count": f.retry_count,
                "resolved": f.resolved,
                "created_at": f.created_at.isoformat(),
            }
            for f in failures
        ],
    }


@admin_router.post("/imports/failures/{failure_id}/retry", summary="Safely retry a failed import record")
def admin_retry_failure(
    failure_id: str,
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.ADMIN))],
    session: Session = Depends(get_db),
):
    try:
        ok, msg, scheme = retry_import_failure(session, failure_id, actor=f"admin:{current_admin.username}")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"success": ok, "message": msg, "scheme_id": scheme.id if scheme else None}


@admin_router.get("/issues", summary="List user-reported scheme data issues")
def admin_list_issues(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    issues = session.scalars(select(SchemeIssueReport).order_by(SchemeIssueReport.created_at.desc()).limit(50)).all()
    return {
        "items": [
            {
                "id": r.id,
                "scheme_id": r.scheme_id,
                "issue_type": r.issue_type,
                "details": r.details,
                "reporter_email": r.reporter_email,
                "status": r.status,
                "admin_notes": r.admin_notes,
                "created_at": r.created_at.isoformat(),
            }
            for r in issues
        ]
    }


@admin_router.get("/audit", summary="Audit log of administrative scheme directory actions")
def admin_audit_log(
    current_admin: Annotated[AdminUser, Depends(require_role(AdminRole.VIEWER))],
    session: Session = Depends(get_db),
):
    logs = session.scalars(
        select(AuditLog)
        .where(AuditLog.target_type.in_(["gov_scheme", "scheme_import_job", "scheme_import_failure", "scheme_category", "scheme_source", "scheme_asset"]))
        .order_by(AuditLog.created_at.desc())
        .limit(50)
    ).all()
    return {
        "items": [
            {
                "id": l.id,
                "actor": l.actor,
                "action": l.action,
                "target_type": l.target_type,
                "target_id": l.target_id,
                "detail": l.detail,
                "created_at": l.created_at.isoformat(),
            }
            for l in logs
        ]
    }
