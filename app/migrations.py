"""Explicit, reversible database migration manager maintaining SQLite WAL compatibility."""
from __future__ import annotations

import datetime as dt
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.db import Base, get_engine
import app.schemes_dir.models  # noqa: F401 - register permanent Schemes Directory tables

MIGRATIONS: list[dict] = [
    {
        "version": "001_phase1_baseline",
        "description": "Phase 1 baseline opportunity, source, evidence, and verification tables",
        "up_sql": [],  # Managed via Base.metadata.create_all for baseline
        "down_sql": [],
    },
    {
        "version": "002_phase2_tender_details",
        "description": "Create tender_details 1-to-1 extension table and indexes for Phase 2 Tender Scout",
        "up_sql": [
            """
            CREATE TABLE IF NOT EXISTS tender_details (
                opportunity_id VARCHAR(32) NOT NULL PRIMARY KEY,
                tender_id VARCHAR(128),
                reference_number VARCHAR(128),
                issuing_authority VARCHAR(255) NOT NULL,
                department VARCHAR(255) NOT NULL DEFAULT 'Not stated',
                tender_category VARCHAR(64) NOT NULL DEFAULT 'Not stated',
                product_category VARCHAR(255) NOT NULL DEFAULT 'Not stated',
                sector VARCHAR(64) NOT NULL DEFAULT 'Other industries',
                estimated_value VARCHAR(128) NOT NULL DEFAULT 'Not published',
                emd_amount VARCHAR(128) NOT NULL DEFAULT 'Not published',
                tender_fee VARCHAR(128) NOT NULL DEFAULT 'Not published',
                document_download_date DATE,
                pre_bid_date DATE,
                pre_bid_details TEXT NOT NULL DEFAULT 'Not published',
                bid_opening_date DATE,
                turnover_requirement VARCHAR(255) NOT NULL DEFAULT 'Not stated',
                experience_requirement TEXT NOT NULL DEFAULT 'Not stated',
                required_registrations JSON NOT NULL DEFAULT '[]',
                msme_preference TEXT NOT NULL DEFAULT 'Not stated',
                eligibility_intelligence JSON NOT NULL DEFAULT '{}',
                tender_status VARCHAR(32) NOT NULL DEFAULT 'open',
                corrigendum_history JSON NOT NULL DEFAULT '[]',
                cancellation_reason TEXT,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(opportunity_id) REFERENCES opportunities (id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_tender_details_tender_id ON tender_details (tender_id)",
            "CREATE INDEX IF NOT EXISTS ix_tender_details_reference_number ON tender_details (reference_number)",
            "CREATE INDEX IF NOT EXISTS ix_tender_details_sector ON tender_details (sector)",
            "CREATE INDEX IF NOT EXISTS ix_tender_details_tender_status ON tender_details (tender_status)",
        ],
        "down_sql": [
            "DROP INDEX IF EXISTS ix_tender_details_tender_status",
            "DROP INDEX IF EXISTS ix_tender_details_sector",
            "DROP INDEX IF EXISTS ix_tender_details_reference_number",
            "DROP INDEX IF EXISTS ix_tender_details_tender_id",
            "DROP TABLE IF EXISTS tender_details",
        ],
    },
    {
        "version": "003_phase3_business_profiles_and_matching",
        "description": "Create private member accounts, business profiles, saved/viewed tracking, and matching config tables for Phase 3",
        "up_sql": [
            """
            CREATE TABLE IF NOT EXISTS member_accounts (
                id VARCHAR(32) NOT NULL PRIMARY KEY,
                email VARCHAR(255) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                display_name VARCHAR(128) NOT NULL,
                active BOOLEAN NOT NULL DEFAULT 1,
                token_version INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                last_login_at DATETIME
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_member_accounts_email ON member_accounts (email)",
            """
            CREATE TABLE IF NOT EXISTS business_profiles (
                id VARCHAR(32) NOT NULL PRIMARY KEY,
                member_id VARCHAR(32) NOT NULL UNIQUE,
                business_name VARCHAR(255) NOT NULL,
                business_type VARCHAR(48) NOT NULL,
                industry VARCHAR(128),
                becci_sector VARCHAR(64) NOT NULL,
                secondary_sectors JSON NOT NULL DEFAULT '[]',
                state VARCHAR(64) NOT NULL,
                district VARCHAR(128),
                business_stage VARCHAR(32) NOT NULL DEFAULT 'micro',
                msme_udyam_status VARCHAR(32) NOT NULL DEFAULT 'unknown',
                gst_status VARCHAR(32) NOT NULL DEFAULT 'unknown',
                entity_type VARCHAR(48) NOT NULL DEFAULT 'sole_proprietorship',
                annual_turnover_lakhs FLOAT,
                years_of_experience FLOAT,
                licences_and_registrations JSON NOT NULL DEFAULT '[]',
                capabilities JSON NOT NULL DEFAULT '[]',
                products_and_services JSON NOT NULL DEFAULT '[]',
                preferred_categories JSON NOT NULL DEFAULT '["tender", "funding", "job"]',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(member_id) REFERENCES member_accounts (id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_business_profiles_member_id ON business_profiles (member_id)",
            "CREATE INDEX IF NOT EXISTS ix_business_profiles_becci_sector ON business_profiles (becci_sector)",
            "CREATE INDEX IF NOT EXISTS ix_business_profiles_state ON business_profiles (state)",
            """
            CREATE TABLE IF NOT EXISTS saved_opportunities (
                id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                member_id VARCHAR(32) NOT NULL,
                opportunity_id VARCHAR(32) NOT NULL,
                notes TEXT,
                created_at DATETIME NOT NULL,
                CONSTRAINT uq_saved_member_opp UNIQUE (member_id, opportunity_id),
                FOREIGN KEY(member_id) REFERENCES member_accounts (id) ON DELETE CASCADE,
                FOREIGN KEY(opportunity_id) REFERENCES opportunities (id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_saved_opportunities_member_id ON saved_opportunities (member_id)",
            """
            CREATE TABLE IF NOT EXISTS opportunity_views (
                id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                member_id VARCHAR(32) NOT NULL,
                opportunity_id VARCHAR(32) NOT NULL,
                view_count INTEGER NOT NULL DEFAULT 1,
                first_viewed_at DATETIME NOT NULL,
                last_viewed_at DATETIME NOT NULL,
                CONSTRAINT uq_viewed_member_opp UNIQUE (member_id, opportunity_id),
                FOREIGN KEY(member_id) REFERENCES member_accounts (id) ON DELETE CASCADE,
                FOREIGN KEY(opportunity_id) REFERENCES opportunities (id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_opportunity_views_member_id ON opportunity_views (member_id)",
            """
            CREATE TABLE IF NOT EXISTS matching_configs (
                id VARCHAR(32) NOT NULL PRIMARY KEY,
                sector_weight FLOAT NOT NULL DEFAULT 30.0,
                geography_weight FLOAT NOT NULL DEFAULT 20.0,
                eligibility_weight FLOAT NOT NULL DEFAULT 25.0,
                deadline_urgency_weight FLOAT NOT NULL DEFAULT 10.0,
                category_preference_weight FLOAT NOT NULL DEFAULT 10.0,
                verification_weight FLOAT NOT NULL DEFAULT 5.0,
                min_score_threshold FLOAT NOT NULL DEFAULT 20.0,
                exclude_expired BOOLEAN NOT NULL DEFAULT 1,
                updated_by VARCHAR(64) NOT NULL DEFAULT 'system',
                updated_at DATETIME NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS match_feedback (
                id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                business_profile_id VARCHAR(32) NOT NULL,
                opportunity_id VARCHAR(32) NOT NULL,
                flag_type VARCHAR(32) NOT NULL,
                reason TEXT NOT NULL,
                actor VARCHAR(64) NOT NULL,
                created_at DATETIME NOT NULL,
                FOREIGN KEY(business_profile_id) REFERENCES business_profiles (id) ON DELETE CASCADE,
                FOREIGN KEY(opportunity_id) REFERENCES opportunities (id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_match_feedback_profile_id ON match_feedback (business_profile_id)",
            "CREATE INDEX IF NOT EXISTS ix_match_feedback_flag_type ON match_feedback (flag_type)",
        ],
        "down_sql": [
            "DROP TABLE IF EXISTS match_feedback",
            "DROP TABLE IF EXISTS matching_configs",
            "DROP TABLE IF EXISTS opportunity_views",
            "DROP TABLE IF EXISTS saved_opportunities",
            "DROP TABLE IF EXISTS business_profiles",
            "DROP TABLE IF EXISTS member_accounts",
        ],
    },
    {
        "version": "004_scheme_details",
        "description": "Create scheme_details 1-to-1 extension table and indexes for Central, Telangana, and AP Government Schemes",
        "up_sql": [
            """
            CREATE TABLE IF NOT EXISTS scheme_details (
                opportunity_id VARCHAR(32) NOT NULL PRIMARY KEY,
                scheme_name VARCHAR(500) NOT NULL,
                government_department VARCHAR(255) NOT NULL,
                geographical_scope VARCHAR(32) NOT NULL,
                beneficiary_classification VARCHAR(64) NOT NULL DEFAULT 'other_eligible',
                beneficiary_categories JSON NOT NULL DEFAULT '[]',
                applicable_castes JSON NOT NULL DEFAULT '[]',
                domicile_required BOOLEAN NOT NULL DEFAULT 0,
                domicile_state VARCHAR(64),
                income_limit VARCHAR(255),
                age_limit VARCHAR(128),
                education_requirement TEXT,
                occupation_requirement TEXT,
                business_eligibility TEXT,
                benefit_type VARCHAR(64) NOT NULL DEFAULT 'other',
                benefit_amount VARCHAR(255),
                source_verification_status VARCHAR(32) NOT NULL DEFAULT 'verified',
                application_status VARCHAR(32) NOT NULL DEFAULT 'open',
                required_documents JSON NOT NULL DEFAULT '[]',
                official_application_url VARCHAR(2048),
                official_guideline_url VARCHAR(2048),
                last_verified_at DATETIME,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(opportunity_id) REFERENCES opportunities (id) ON DELETE CASCADE
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_scheme_details_scope ON scheme_details (geographical_scope)",
            "CREATE INDEX IF NOT EXISTS ix_scheme_details_classification ON scheme_details (beneficiary_classification)",
            "CREATE INDEX IF NOT EXISTS ix_scheme_details_domicile ON scheme_details (domicile_state)",
            "CREATE INDEX IF NOT EXISTS ix_scheme_details_app_status ON scheme_details (application_status)",
            "CREATE INDEX IF NOT EXISTS ix_scheme_details_ver_status ON scheme_details (source_verification_status)",
        ],
        "down_sql": [
            "DROP INDEX IF EXISTS ix_scheme_details_ver_status",
            "DROP INDEX IF EXISTS ix_scheme_details_app_status",
            "DROP INDEX IF EXISTS ix_scheme_details_domicile",
            "DROP INDEX IF EXISTS ix_scheme_details_classification",
            "DROP INDEX IF EXISTS ix_scheme_details_scope",
            "DROP TABLE IF EXISTS scheme_details",
        ],
    },
    {
        "version": "005_dlq_records",
        "description": "Create dlq_records table for dead-letter queue tracking of scraper and Apify webhook failures",
        "up_sql": [
            """
            CREATE TABLE IF NOT EXISTS dlq_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id VARCHAR(64),
                category VARCHAR(32),
                stage VARCHAR(64) NOT NULL,
                error_reason TEXT NOT NULL,
                raw_payload JSON NOT NULL DEFAULT '{}',
                retry_count INTEGER NOT NULL DEFAULT 0,
                resolved BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_dlq_records_source_id ON dlq_records (source_id)",
            "CREATE INDEX IF NOT EXISTS ix_dlq_records_category ON dlq_records (category)",
            "CREATE INDEX IF NOT EXISTS ix_dlq_records_stage ON dlq_records (stage)",
            "CREATE INDEX IF NOT EXISTS ix_dlq_records_resolved ON dlq_records (resolved)",
        ],
        "down_sql": [
            "DROP INDEX IF EXISTS ix_dlq_records_resolved",
            "DROP INDEX IF EXISTS ix_dlq_records_stage",
            "DROP INDEX IF EXISTS ix_dlq_records_category",
            "DROP INDEX IF EXISTS ix_dlq_records_source_id",
            "DROP TABLE IF EXISTS dlq_records",
        ],
    },
    {
        "version": "006_ai_intelligence",
        "description": "Create ai_extraction_cache and ai_usage_logs for DeepSeek AI intelligence layer",
        "up_sql": [
            """
            CREATE TABLE IF NOT EXISTS ai_extraction_cache (
                cache_key VARCHAR(64) PRIMARY KEY,
                model VARCHAR(64) NOT NULL,
                response_json JSON NOT NULL DEFAULT '{}',
                created_at DATETIME NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_ai_extraction_cache_model ON ai_extraction_cache (model)",
            """
            CREATE TABLE IF NOT EXISTS ai_usage_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id VARCHAR(64) NOT NULL,
                model VARCHAR(64) NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd FLOAT NOT NULL DEFAULT 0.0,
                created_at DATETIME NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_ai_usage_logs_agent_id ON ai_usage_logs (agent_id)",
            "CREATE INDEX IF NOT EXISTS ix_ai_usage_logs_model ON ai_usage_logs (model)",
        ],
        "down_sql": [
            "DROP INDEX IF EXISTS ix_ai_usage_logs_model",
            "DROP INDEX IF EXISTS ix_ai_usage_logs_agent_id",
            "DROP TABLE IF EXISTS ai_usage_logs",
            "DROP INDEX IF EXISTS ix_ai_extraction_cache_model",
            "DROP TABLE IF EXISTS ai_extraction_cache",
        ],
    },
    {
        "version": "007_unified_schema_and_source_registry",
        "description": "Add 30-category unified fields, district, bc_relevance, deadline intelligence, and central source registry",
        "up_sql": [
            "ALTER TABLE opportunities ADD COLUMN district VARCHAR(128)",
            "ALTER TABLE opportunities ADD COLUMN beneficiary_type VARCHAR(64)",
            "ALTER TABLE opportunities ADD COLUMN bc_relevance VARCHAR(64) DEFAULT 'general_open'",
            "ALTER TABLE opportunities ADD COLUMN opportunity_value FLOAT",
            "ALTER TABLE opportunities ADD COLUMN currency VARCHAR(16) DEFAULT 'INR'",
            "ALTER TABLE opportunities ADD COLUMN clean_title VARCHAR(500)",
            "ALTER TABLE opportunities ADD COLUMN original_document_reference VARCHAR(255)",
            "ALTER TABLE opportunities ADD COLUMN application_instructions TEXT",
            "ALTER TABLE opportunities ADD COLUMN amendment_detected_at DATETIME",
            "ALTER TABLE opportunities ADD COLUMN data_quality_score FLOAT DEFAULT 1.0",
            "ALTER TABLE opportunities ADD COLUMN realtime_status VARCHAR(32) DEFAULT 'open'",
            "ALTER TABLE opportunities ADD COLUMN days_remaining INTEGER",
            "CREATE INDEX IF NOT EXISTS ix_opp_realtime_status ON opportunities (realtime_status)",
            "CREATE INDEX IF NOT EXISTS ix_opp_bc_relevance ON opportunities (bc_relevance)",
            "CREATE INDEX IF NOT EXISTS ix_opp_district ON opportunities (district)",
            "ALTER TABLE tender_details ADD COLUMN work_description TEXT",
            "ALTER TABLE tender_details ADD COLUMN tender_location VARCHAR(255)",
            "ALTER TABLE tender_details ADD COLUMN bid_submission_start DATETIME",
            "ALTER TABLE tender_details ADD COLUMN technical_bid_opening DATETIME",
            "ALTER TABLE tender_details ADD COLUMN required_certificates JSON DEFAULT '[]'",
            "ALTER TABLE tender_details ADD COLUMN document_page_evidence JSON DEFAULT '{}'",
            "ALTER TABLE tender_details ADD COLUMN plain_language_summary TEXT",
            """
            CREATE TABLE IF NOT EXISTS central_source_registry (
                id VARCHAR(64) NOT NULL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                domain VARCHAR(255) NOT NULL,
                source_type VARCHAR(64) NOT NULL,
                supported_categories JSON NOT NULL DEFAULT '[]',
                geographic_coverage JSON NOT NULL DEFAULT '[]',
                supported_methods JSON NOT NULL DEFAULT '[]',
                auth_requirements VARCHAR(64) NOT NULL DEFAULT 'none',
                update_frequency_minutes INTEGER NOT NULL DEFAULT 720,
                last_successful_fetch DATETIME,
                last_successful_verification DATETIME,
                health_status VARCHAR(32) NOT NULL DEFAULT 'healthy',
                terms_notes TEXT NOT NULL DEFAULT '',
                known_limitations TEXT NOT NULL DEFAULT '',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_source_reg_domain ON central_source_registry (domain)",
            "CREATE INDEX IF NOT EXISTS ix_source_reg_health ON central_source_registry (health_status)",
        ],
        "down_sql": [
            "DROP INDEX IF EXISTS ix_source_reg_health",
            "DROP INDEX IF EXISTS ix_source_reg_domain",
            "DROP TABLE IF EXISTS central_source_registry",
            "DROP INDEX IF EXISTS ix_opp_district",
            "DROP INDEX IF EXISTS ix_opp_bc_relevance",
            "DROP INDEX IF EXISTS ix_opp_realtime_status",
        ],
    },
]


def ensure_migrations_table(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version VARCHAR(64) PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at VARCHAR(64) NOT NULL
                )
                """
            )
        )


def list_applied_migrations(engine: Engine | None = None) -> list[dict]:
    eng = engine or get_engine()
    ensure_migrations_table(eng)
    with eng.connect() as conn:
        rows = conn.execute(
            text("SELECT version, description, applied_at FROM schema_migrations ORDER BY version ASC")
        ).fetchall()
    return [{"version": r[0], "description": r[1], "applied_at": r[2]} for r in rows]


def run_migrations(engine: Engine | None = None) -> list[str]:
    """Applies any pending migrations idempotently, preserving existing rows."""
    eng = engine or get_engine()
    Base.metadata.create_all(bind=eng)
    ensure_migrations_table(eng)
    applied = {m["version"] for m in list_applied_migrations(eng)}
    newly_applied: list[str] = []
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()

    with eng.begin() as conn:
        for mig in MIGRATIONS:
            v = mig["version"]
            if v in applied:
                continue
            for stmt in mig["up_sql"]:
                try:
                    conn.execute(text(stmt))
                except Exception as ex:
                    if "duplicate column name" in str(ex).lower():
                        continue
                    raise ex
            conn.execute(
                text("INSERT INTO schema_migrations (version, description, applied_at) VALUES (:v, :d, :a)"),
                {"v": v, "d": mig["description"], "a": now_iso},
            )
            newly_applied.append(v)
    return newly_applied


def rollback_migration(version: str, engine: Engine | None = None) -> bool:
    """Reverses a specific migration version if applied."""
    eng = engine or get_engine()
    ensure_migrations_table(eng)
    applied = {m["version"] for m in list_applied_migrations(eng)}
    if version not in applied:
        return False
    target = next((m for m in MIGRATIONS if m["version"] == version), None)
    if not target:
        raise ValueError(f"Unknown migration version: {version}")

    with eng.begin() as conn:
        for stmt in target["down_sql"]:
            conn.execute(text(stmt))
        conn.execute(text("DELETE FROM schema_migrations WHERE version = :v"), {"v": version})
    return True
