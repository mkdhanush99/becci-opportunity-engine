# BECCI Government Schemes & Benefits Directory — Phase A Audit & Architecture

**Organisation:** Bahujan Entrepreneurs Chamber for Commerce & Industry (BECCI) — Section 8 Company  
**Brand Promise:** Building Businesses • Building Bharat | *Where Community Meets Commerce*  
**Canonical Domains:** `member.becci.in` (Member Portal), `admin.becci.in` (Admin Portal) — `https://becci.in/` untouched.  
**Audit Date:** 2026-12-12  

---

## 1. Phase A — Existing Platform & BECCI Engine Inventory Audit

### 1.1 Existing Architecture
- **Backend (`becci-opportunity-engine`):** FastAPI 0.115+, SQLAlchemy 2.0+, Pydantic v2, SQLite (`data/becci.db`), HMAC-signed Bearer tokens isolating Admin RBAC (`viewer`, `reviewer`, `admin`) from Member accounts (`MemberAccount` + `BusinessProfile`).
- **Frontend (`becci-opportunity-portal`):** React 18 + TypeScript + Vite 5 + React Router v6 + Tailwind CSS v3. Existing routes: `/opportunities`, `/opportunities/:id`, `/member/login`, `/member/register`, `/member/onboarding`, `/member/dashboard`, `/admin/dashboard`, `/glassy`.
- **Existing Scheme Data:** `opportunities` table (filtered by `category = 'funding'`) joined 1-to-1 with `scheme_details`.

### 1.2 Actual BECCI Engine Scheme Inventory (Audited 2026-12-12)
- **Total Opportunity Records in Engine:** `490` (`405` tenders, `64` funding/schemes/scholarships/grants, `21` government jobs).
- **Unique Scheme/Funding/Scholarship/Grant Records Available:** **`64`** (`59` with structured `scheme_details` rows):
  - `birac-grants` (DBT-BIRAC National Startup & Innovation CFPs): **24**
  - `nsp-scholarships` (National Scholarship Portal AY 2026-27 — PM YASASVI OBC/EBC/DNT, AICTE, UGC, MNRE, MHA, Labour): **21**
  - `nbcfdc-schemes` (National Backward Classes Finance & Development Corp + MoSJE Central schemes): **8**
  - State verified BC Welfare schemes (Telangana ePASS/MJPVN/BC Subsidy + AP RTF/MTF/NTR Videshi Vidyadharana/OBMMS): **7**
  - `sidbi-schemes` (SIDBI PRAYAAS, Direct Loans, Green Finance): **3**
  - `sidbi-tenders` (routed Innovation Challenge Fund): **1**
- **Geographic Breakdown:** National (`45`), Pan-India/Unset (`12`), Andhra Pradesh (`4`), Telangana (`3`).
- **Verification / Lifecycle Status in Engine:** `published` (`41`), `expired` (`23`).
- **Available Official Document Attachments:** **`38` official PDF URLs** (NSP Scheme Specifications & FAQs on `scholarships.gov.in`).
- **Logos / Banners Currently Stored Locally:** `0` (none cached locally — previously only external URLs existed).

### 1.3 Gaps Identified vs. Permanent Directory Requirements
1. **No dedicated permanent Scheme Directory schema:** Existing `scheme_details` is tightly coupled 1-to-1 to crawler `opportunities` without multi-category taxonomy, India-wide state/district many-to-many geography, full scheme lifecycle (`imported`, `needs_review`, `verified`, `published`, `update_required`, `expired`, `retired`, `rejected`), or explicit retirement/reconciliation.
2. **No editable Category Master (A–J):** Categories were flat enum values rather than an admin-editable parent/subcategory table supporting multi-category assignment.
3. **No permanent local Asset / PDF Storage:** Official PDFs and department emblems were external links; if the source website or Engine goes offline, attachments break.
4. **No decoupled BECCI Engine Sync Adapter:** No server-side adapter using `BECCI_ENGINE_API_BASE_URL`, `BECCI_ENGINE_API_KEY`, `BECCI_ENGINE_API_SECRET`, `BECCI_ENGINE_WEBHOOK_SECRET`, `BECCI_ENGINE_SYNC_ENABLED` with idempotent upserts, import job logs, retryable failure queue, duplicate candidate detection, and offline resilience.
5. **No dedicated Member `/schemes` & `/schemes/:slug` experience** with multi-category + state/district filters, deterministic "Check my eligibility" tool, bookmarks, recently viewed, and "Report outdated/incorrect info".
6. **No Admin `/admin/schemes` management workspace** with RBAC-protected CRUD, verification/retirement workflow, duplicate merge, category/source master editors, import trigger/retry, and full audit change history.

---

## 2. Target Permanent Architecture (Phases B–F)

### 2.1 Permanent Relational Database Tables (`app/schemes_dir/models.py`)
1. `scheme_categories` — Configurable A–J Category & Subcategory Master (editable by admins without deployment).
2. `geo_states` & `geo_districts` — Reusable India-wide 36 States/UTs + Priority Telangana (33 districts) & Andhra Pradesh (26 districts) taxonomy.
3. `scheme_sources` — Source trust hierarchy (`official_portal`, `ministry_publication`, `official_notification`, `financial_institution`, `discovery_lead`).
4. `gov_schemes` — Permanent, independent Government Scheme master record with `id`, `engine_record_id`, `slug`, full metadata, financial fields, eligibility rules, FAQs, verification status, confidence score, checksum/fingerprint, and `retired_at`.
5. `gov_scheme_category_links` — Many-to-many links between schemes and multiple categories/subcategories.
6. `gov_scheme_geo_links` — Many-to-many links supporting `national`, `state`, `multi_state`, `district`, and `regional` coverage without duplicating national schemes.
7. `scheme_assets` — Permanent server-side asset registry (`data/scheme_assets/`) storing downloaded official PDFs, notifications, and neutral/official emblems with SHA-256 checksum, file size, MIME type, attribution, licensing status, and last-checked date.
8. `scheme_versions` — Immutable version history capturing every field change, actor, and diff snapshot.
9. `scheme_import_jobs` & `scheme_import_failures` — Sync execution audit logs, checkpoints, counts (`fetched`, `created`, `updated`, `unchanged`, `duplicates`, `failed`), and retryable failed-record queue.
10. `scheme_bookmarks`, `scheme_views`, `scheme_issue_reports` — Member saved schemes, recently viewed tracker, and crowd-sourced outdated/incorrect reporting.

### 2.2 BECCI Engine Integration Adapter (`app/schemes_dir/engine_adapter.py`)
- Strictly **server-side** (`BECCI_ENGINE_API_BASE_URL`, `BECCI_ENGINE_API_KEY`, `BECCI_ENGINE_API_SECRET`, `BECCI_ENGINE_WEBHOOK_SECRET`, `BECCI_ENGINE_SYNC_ENABLED`). Secrets are never serialized to any frontend endpoint or bundle.
- Supports 4 pluggable modes under one unified `BecciEngineAdapter` interface:
  1. `http_api`: Connects to a remote BECCI Engine API endpoint with `X-API-Key` / Bearer auth.
  2. `local_engine`: Reads genuine live crawled scheme records directly from the local BECCI Engine repository (`opportunities` + `scheme_details`).
  3. `mock_api`: Built-in deterministic mock Engine client backed by real extracted scheme fixtures for offline dev/testing.
  4. `export_json`: Admin-approved JSON export file importer.
- **Idempotency & Safe Retirement:** Upserts match on `engine_record_id` first, then canonical normalized title + authority fingerprint. Missing records from a single sync run are **never deleted**; they are flagged for admin reconciliation/retirement.

### 2.3 Permanent Asset Storage (`app/schemes_dir/asset_store.py`)
- Storage directory: `data/scheme_assets/<asset_id>.<ext>` served via `GET /api/v1/schemes-directory/assets/{asset_id}`.
- Strict allowlist (`application/pdf`, `image/png`, `image/jpeg`, `image/webp`, `image/svg+xml`), max 15 MB, magic-byte validation, SHA-256 deduplication, and sanitized filenames.
- Never hotlinks external PDFs/logos directly in the UI; always serves local cached assets with original source attribution and neutral SVG placeholders when reuse rights are unclear.

### 2.4 API Contract & Routes
- **Public / Member API (`/api/v1/schemes-directory`):**
  - `GET /schemes` — Server-side paginated search & multi-filter (state, district, category, subcategory, beneficiary, community, gender, benefit_type, status, featured, open_only, sort).
  - `GET /schemes/{slug}` — Full permanent scheme detail + cached local assets + similar schemes + official attribution.
  - `POST /schemes/{slug}/check-eligibility` — Deterministic informational eligibility evaluator returning `likely_eligible | potentially_eligible | not_eligible | insufficient_information` with exact clause-by-clause reasons and disclaimer.
  - `GET /taxonomy` — Categories A–J, Indian States/UTs, Telangana/AP districts, filter facets.
  - `GET /assets/{asset_id}` — Permanent local file download/view (works offline!).
  - `POST /schemes/{slug}/report` — Submit outdated/incorrect info report.
  - Member-authenticated (`get_current_member`): `GET/POST/DELETE /bookmarks`, `GET/POST /recent-views`, `GET /recommended`.
- **Admin API (`/api/admin/schemes-directory`, protected by `require_role(AdminRole.REVIEWER / ADMIN)`):**
  - `GET /overview` — Counts by status, state, category, source, expired, upcoming deadlines, incomplete, duplicate candidates, failed imports.
  - `GET /schemes`, `POST /schemes`, `GET /schemes/{id}`, `PATCH /schemes/{id}`, `POST /schemes/{id}/transition` (`approve`, `publish`, `verify`, `reject`, `mark_outdated`, `retire`, `restore`).
  - `GET /schemes/{id}/versions` — Full immutable change history.
  - `POST /schemes/{id}/merge` — Safe duplicate merge with audit trail.
  - `POST /schemes/{id}/assets` — Upload/attach permanent PDF or logo asset (type & size validated).
  - `GET/POST/PATCH/DELETE /categories` — Live Category Master editor.
  - `GET/POST/PATCH /sources` — Official Source Registry & trust hierarchy manager.
  - `POST /imports/sync` — Trigger full/incremental Engine sync (`local_engine` | `http_api` | `mock_api`).
  - `POST /imports/json` — Import approved Engine JSON export.
  - `GET /imports` — Import job logs & failed records; `POST /imports/failures/{id}/retry` — Safe retry of failed import items.
  - `GET /issues`, `PATCH /issues/{id}` — Review member-reported data issues.
  - `GET /audit` — Full audit log for all administrative scheme actions.
