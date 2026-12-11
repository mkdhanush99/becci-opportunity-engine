"""Permanent relational models for BECCI Government Schemes & Benefits Directory.

Designed for tens of thousands of schemes across India (Central, State, Multi-state, District, Regional)
with full multi-category taxonomy, permanent local asset/PDF registry, source trust hierarchy,
versioning, idempotent import checkpoints, retryable failures, member bookmarks/views, and issue reports.
"""
from __future__ import annotations

import datetime as dt
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models import TZDateTime, new_id, utcnow


# --------------------------------------------------------------------------- 1. Editable Category Master (A–J)
class SchemeCategory(Base):
    """Admin-configurable Category & Subcategory Master (A–J). Editable without code deployment."""
    __tablename__ = "dir_scheme_categories"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    slug: Mapped[str] = mapped_column(String(96), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    group_code: Mapped[str] = mapped_column(String(8), index=True)  # A..J
    parent_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("dir_scheme_categories.id", ondelete="SET NULL"), index=True
    )
    description: Mapped[str | None] = mapped_column(Text)
    icon_name: Mapped[str] = mapped_column(String(48), default="Layers")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- 2. Reusable Multi-State & District Model
class GeoState(Base):
    """All Indian States & Union Territories plus NATIONAL sentinel, prioritized for Telangana & Andhra Pradesh."""
    __tablename__ = "dir_geo_states"

    code: Mapped[str] = mapped_column(String(16), primary_key=True)  # e.g. IN-TG, IN-AP, IN-ALL
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(24), default="state")  # national | state | union_territory
    priority_rank: Mapped[int] = mapped_column(Integer, default=50, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class GeoDistrict(Base):
    """Districts under any Indian State/UT (seeded with all 33 Telangana & 26 Andhra Pradesh districts)."""
    __tablename__ = "dir_geo_districts"
    __table_args__ = (UniqueConstraint("state_code", "name", name="uq_dir_district_state_name"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state_code: Mapped[str] = mapped_column(String(16), ForeignKey("dir_geo_states.code", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# --------------------------------------------------------------------------- 3. Official Source Trust Registry
class DirectorySource(Base):
    """Official government & institutional source registry with trust hierarchy (1=Official Portal .. 5=Lead)."""
    __tablename__ = "dir_scheme_sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(240))
    authority_name: Mapped[str] = mapped_column(String(240))
    official_domain: Mapped[str] = mapped_column(String(255), index=True)
    base_url: Mapped[str] = mapped_column(String(1024))
    jurisdiction_level: Mapped[str] = mapped_column(String(24), default="central")  # central | state | district
    state_code: Mapped[str | None] = mapped_column(String(16), ForeignKey("dir_geo_states.code", ondelete="SET NULL"), index=True)
    trust_tier: Mapped[int] = mapped_column(Integer, default=1)  # 1..5 hierarchy
    source_type: Mapped[str] = mapped_column(String(48), default="official_portal")
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- 4. Permanent Government Scheme Master
class GovScheme(Base):
    """Permanent, independent Government Scheme record that remains readable even if Engine is offline."""
    __tablename__ = "dir_gov_schemes"
    __table_args__ = (
        Index("ix_dir_scheme_pub_status", "verification_status", "application_status", "application_deadline"),
        Index("ix_dir_scheme_geo_level", "geo_level", "verification_status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    engine_record_id: Mapped[str | None] = mapped_column(String(160), unique=True, index=True)
    slug: Mapped[str] = mapped_column(String(240), unique=True, index=True)

    # Core Identity
    name: Mapped[str] = mapped_column(String(500), index=True)
    alternative_names: Mapped[list] = mapped_column(JSON, default=list)
    short_description: Mapped[str] = mapped_column(Text, default="")
    detailed_description: Mapped[str | None] = mapped_column(Text)
    objective: Mapped[str | None] = mapped_column(Text)
    scheme_type: Mapped[str] = mapped_column(String(64), index=True, default="subsidy")  # subsidy|grant|scholarship|loan|credit_guarantee|training|welfare|incentive|fellowship
    geo_level: Mapped[str] = mapped_column(String(24), index=True, default="national")  # national|state|multi_state|district|regional

    # Issuing Authority
    issuing_ministry: Mapped[str | None] = mapped_column(String(255), index=True)
    issuing_department: Mapped[str | None] = mapped_column(String(255), index=True)
    implementing_agency: Mapped[str | None] = mapped_column(String(255))

    # Official Links (never third-party intermediary)
    official_website_url: Mapped[str | None] = mapped_column(String(2048))
    official_application_url: Mapped[str | None] = mapped_column(String(2048))
    application_portal: Mapped[str | None] = mapped_column(String(255))
    official_guidelines_url: Mapped[str | None] = mapped_column(String(2048))
    notification_url: Mapped[str | None] = mapped_column(String(2048))

    # Dates & Application Status
    launch_date: Mapped[dt.date | None] = mapped_column(Date)
    application_open_date: Mapped[dt.date | None] = mapped_column(Date)
    application_deadline: Mapped[dt.date | None] = mapped_column(Date, index=True)
    application_status: Mapped[str] = mapped_column(String(32), index=True, default="open")  # open|closing_soon|ongoing|closed|upcoming|unknown

    # Eligibility Criteria (structured + readable, never invented)
    beneficiary_types: Mapped[list] = mapped_column(JSON, default=list)  # women, students, msme, farmers, artisans, youth, pwd, senior_citizens, startups, entrepreneurs
    community_eligibility: Mapped[list] = mapped_column(JSON, default=list)  # General, OBC, BC-A..E, SC, ST, EBC, DNT, Minority, All
    gender_eligibility: Mapped[str | None] = mapped_column(String(64))  # All | Female | Male | Transgender
    age_eligibility: Mapped[str | None] = mapped_column(String(160))
    age_min: Mapped[int | None] = mapped_column(Integer)
    age_max: Mapped[int | None] = mapped_column(Integer)
    income_eligibility: Mapped[str | None] = mapped_column(String(255))
    income_limit_inr: Mapped[int | None] = mapped_column(Integer)
    education_eligibility: Mapped[str | None] = mapped_column(Text)
    business_type_eligibility: Mapped[str | None] = mapped_column(Text)
    enterprise_size: Mapped[str | None] = mapped_column(String(128))
    geographic_eligibility: Mapped[str | None] = mapped_column(Text)
    eligibility_summary: Mapped[str | None] = mapped_column(Text)

    # Financial Benefits (null if officially unspecified — never fabricated)
    financial_benefits: Mapped[str | None] = mapped_column(Text)
    subsidy_amount_or_pct: Mapped[str | None] = mapped_column(String(255))
    loan_amount: Mapped[str | None] = mapped_column(String(255))
    interest_rate: Mapped[str | None] = mapped_column(String(160))
    grant_amount: Mapped[str | None] = mapped_column(String(255))
    contribution_margin: Mapped[str | None] = mapped_column(String(255))

    # Process, Docs & Support
    required_documents: Mapped[list] = mapped_column(JSON, default=list)
    application_process: Mapped[list] = mapped_column(JSON, default=list)
    selection_process: Mapped[str | None] = mapped_column(Text)
    contact_info: Mapped[dict] = mapped_column(JSON, default=dict)
    faqs: Mapped[list] = mapped_column(JSON, default=list)

    # Provenance, Quality & Lifecycle
    source_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("dir_scheme_sources.id", ondelete="SET NULL"), index=True)
    source_urls: Mapped[list] = mapped_column(JSON, default=list)
    source_published_at: Mapped[dt.date | None] = mapped_column(Date)
    last_verified_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())
    last_crawled_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, onupdate=utcnow)

    data_confidence: Mapped[float] = mapped_column(Float, default=0.75)
    # imported | needs_review | verified | published | update_required | expired | retired | rejected
    verification_status: Mapped[str] = mapped_column(String(32), index=True, default="imported")
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    content_fingerprint: Mapped[str] = mapped_column(String(64), index=True, default="")
    duplicate_of_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="SET NULL"), index=True)
    retired_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())
    retirement_reason: Mapped[str | None] = mapped_column(Text)
    missing_from_last_sync: Mapped[bool] = mapped_column(Boolean, default=False)

    # Relationships
    category_links: Mapped[list[GovSchemeCategoryLink]] = relationship(
        back_populates="scheme", cascade="all, delete-orphan"
    )
    geo_links: Mapped[list[GovSchemeGeoLink]] = relationship(
        back_populates="scheme", cascade="all, delete-orphan"
    )
    assets: Mapped[list[SchemeAsset]] = relationship(
        back_populates="scheme", cascade="all, delete-orphan"
    )
    versions: Mapped[list[SchemeVersion]] = relationship(
        back_populates="scheme", cascade="all, delete-orphan", order_by="SchemeVersion.version_number.desc()"
    )


class GovSchemeCategoryLink(Base):
    """Many-to-many link allowing a scheme to belong to multiple categories and subcategories."""
    __tablename__ = "dir_gov_scheme_categories"
    __table_args__ = (UniqueConstraint("scheme_id", "category_id", name="uq_dir_scheme_cat"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[str] = mapped_column(String(64), ForeignKey("dir_scheme_categories.id", ondelete="CASCADE"), index=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)

    scheme: Mapped[GovScheme] = relationship(back_populates="category_links")
    category: Mapped[SchemeCategory] = relationship()


class GovSchemeGeoLink(Base):
    """Many-to-many geographic link supporting National, State, Multi-state, and District coverage."""
    __tablename__ = "dir_gov_scheme_geos"
    __table_args__ = (UniqueConstraint("scheme_id", "state_code", "district_id", name="uq_dir_scheme_geo"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    state_code: Mapped[str] = mapped_column(String(16), ForeignKey("dir_geo_states.code", ondelete="CASCADE"), index=True)
    district_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("dir_geo_districts.id", ondelete="SET NULL"), index=True)

    scheme: Mapped[GovScheme] = relationship(back_populates="geo_links")
    state: Mapped[GeoState] = relationship()
    district: Mapped[GeoDistrict | None] = relationship()


# --------------------------------------------------------------------------- 5. Permanent Asset & Document Storage
class SchemeAsset(Base):
    """Permanent locally-stored PDF guidelines, notifications, and official/neutral emblems."""
    __tablename__ = "dir_scheme_assets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    asset_type: Mapped[str] = mapped_column(String(32), index=True)  # logo | banner | photo | guideline_pdf | notification_pdf | eligibility_doc | attachment
    title: Mapped[str] = mapped_column(String(255))
    original_source_url: Mapped[str | None] = mapped_column(String(2048))
    storage_key: Mapped[str] = mapped_column(String(255), index=True)
    mime_type: Mapped[str] = mapped_column(String(120))
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    sha256_checksum: Mapped[str] = mapped_column(String(64), index=True)
    source_attribution: Mapped[str | None] = mapped_column(String(255))
    license_status: Mapped[str] = mapped_column(String(64), default="official_public_document")
    is_placeholder: Mapped[bool] = mapped_column(Boolean, default=False)
    downloaded_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    last_checked_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)

    scheme: Mapped[GovScheme] = relationship(back_populates="assets")


# --------------------------------------------------------------------------- 6. Change History & Versioning
class SchemeVersion(Base):
    """Immutable audit snapshot created on every scheme creation, sync update, or admin edit."""
    __tablename__ = "dir_scheme_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1)
    actor: Mapped[str] = mapped_column(String(128))
    change_summary: Mapped[str] = mapped_column(String(500))
    changed_fields: Mapped[list] = mapped_column(JSON, default=list)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, index=True)

    scheme: Mapped[GovScheme] = relationship(back_populates="versions")


# --------------------------------------------------------------------------- 7. Engine Sync Jobs & Failed-Record Retry Queue
class SchemeImportJob(Base):
    """Auditable import & synchronisation job log with checkpoints and counters."""
    __tablename__ = "dir_scheme_import_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    adapter_mode: Mapped[str] = mapped_column(String(32), index=True)  # http_api | local_engine | mock_api | export_json
    sync_mode: Mapped[str] = mapped_column(String(24), default="incremental")  # full | incremental | manual
    triggered_by: Mapped[str] = mapped_column(String(128), default="system")
    status: Mapped[str] = mapped_column(String(24), index=True, default="running")  # running | completed | completed_with_errors | failed
    checkpoint_cursor: Mapped[str | None] = mapped_column(String(255))
    records_fetched: Mapped[int] = mapped_column(Integer, default=0)
    records_created: Mapped[int] = mapped_column(Integer, default=0)
    records_updated: Mapped[int] = mapped_column(Integer, default=0)
    records_unchanged: Mapped[int] = mapped_column(Integer, default=0)
    records_duplicates: Mapped[int] = mapped_column(Integer, default=0)
    records_failed: Mapped[int] = mapped_column(Integer, default=0)
    assets_cached: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, index=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())


class SchemeImportFailure(Base):
    """Dead-letter failed import records with raw payload for safe retry."""
    __tablename__ = "dir_scheme_import_failures"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_scheme_import_jobs.id", ondelete="CASCADE"), index=True)
    engine_record_id: Mapped[str | None] = mapped_column(String(160), index=True)
    raw_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    error_message: Mapped[str] = mapped_column(Text)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())


# --------------------------------------------------------------------------- 8. Member Bookmarks, Views & Issue Reports
class SchemeBookmark(Base):
    __tablename__ = "dir_scheme_bookmarks"
    __table_args__ = (UniqueConstraint("member_id", "scheme_id", name="uq_dir_member_bookmark"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member_id: Mapped[str] = mapped_column(String(32), ForeignKey("member_accounts.id", ondelete="CASCADE"), index=True)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    notes: Mapped[str | None] = mapped_column(Text)
    deadline_alert_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)


class SchemeView(Base):
    __tablename__ = "dir_scheme_views"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member_id: Mapped[str] = mapped_column(String(32), ForeignKey("member_accounts.id", ondelete="CASCADE"), index=True)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    viewed_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, index=True)


class SchemeIssueReport(Base):
    """Allows members/users to report outdated, expired, or incorrect scheme information."""
    __tablename__ = "dir_scheme_issue_reports"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scheme_id: Mapped[str] = mapped_column(String(32), ForeignKey("dir_gov_schemes.id", ondelete="CASCADE"), index=True)
    reporter_member_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("member_accounts.id", ondelete="SET NULL"))
    reporter_email: Mapped[str | None] = mapped_column(String(255))
    issue_type: Mapped[str] = mapped_column(String(48))  # outdated_deadline | broken_link | incorrect_eligibility | scheme_discontinued | other
    details: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), index=True, default="open")  # open | reviewed | resolved | dismissed
    admin_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow, index=True)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime())
