"""BECCI Engine Integration Adapter & Idempotent Synchronisation Pipeline.

Supports:
- http_api: Server-side authenticated requests to BECCI_ENGINE_API_BASE_URL using BECCI_ENGINE_API_KEY/SECRET
- local_engine: Reads genuine crawled funding/scheme records from local BECCI Engine tables
- mock_api: Deterministic mock Engine backed by real official scheme fixtures for offline dev/testing
- export_json: Admin-approved JSON export import

Guarantees:
- Idempotency via engine_record_id + normalized title/authority fingerprint
- Immutable SchemeVersion history on every insert/update
- Safe non-destructive reconciliation (missing records flagged, never silently deleted)
- Strict expired-date enforcement (deadline < today never shown as open)
- Permanent local asset & PDF caching (works even when Engine or source website is offline)
- Failed-record dead-letter table with safe retry
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import urlparse

import httpx
from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditLog, Opportunity, SchemeDetail, new_id, utcnow
from app.pipeline.extraction import parse_date
from app.schemes_dir.asset_store import (
    download_and_store_remote_asset,
    ensure_scheme_emblem,
    sanitize_text,
    sanitize_url,
)
from app.schemes_dir.models import (
    DirectorySource,
    GeoDistrict,
    GeoState,
    GovScheme,
    GovSchemeCategoryLink,
    GovSchemeGeoLink,
    SchemeCategory,
    SchemeImportFailure,
    SchemeImportJob,
    SchemeVersion,
)


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "scheme").lower()).strip("-")
    return s[:180] or "scheme"


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _fingerprint(name: str, authority: str, deadline: str | None, benefits: str | None) -> str:
    raw = "|".join([_norm_key(name), _norm_key(authority), str(deadline or ""), _norm_key(benefits or "")[:240]])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _confidence_float(val: Any) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    mapping = {"high": 0.95, "medium": 0.80, "low": 0.55}
    if isinstance(val, str):
        v = val.strip().lower()
        if v in mapping:
            return mapping[v]
        try:
            return float(v)
        except ValueError:
            return 0.80
    return 0.85


def _parse_income_inr(text: str | None) -> int | None:
    if not text:
        return None
    t = text.replace(",", "").lower()
    m_lakh = re.search(r"(\d+(?:\.\d+)?)\s*(?:lakh|lac)", t)
    if m_lakh:
        return int(float(m_lakh.group(1)) * 100_000)
    m_rs = re.search(r"(?:₹|rs\.?|inr)\s*(\d{4,9})", t)
    if m_rs:
        return int(m_rs.group(1))
    return None


def _parse_age_bounds(text: str | None) -> tuple[int | None, int | None]:
    if not text:
        return None, None
    t = text.lower()
    m_range = re.search(r"(\d{1,2})\s*(?:to|-|–)\s*(\d{1,2})", t)
    if m_range:
        return int(m_range.group(1)), int(m_range.group(2))
    m_below = re.search(r"(?:below|under|up\s+to|<=|≤)\s*(\d{1,2})", t)
    if m_below:
        return None, int(m_below.group(1))
    m_above = re.search(r"(?:above|minimum|min|>=|≥)\s*(\d{1,2})", t)
    if m_above:
        return int(m_above.group(1)), None
    return None, None


def infer_categories(record: dict[str, Any]) -> list[str]:
    """Deterministically maps a real scheme record to one or more A-J Category Master IDs."""
    text = " ".join(
        [
            str(record.get("name") or ""),
            str(record.get("short_description") or ""),
            str(record.get("issuing_ministry") or ""),
            str(record.get("issuing_department") or ""),
            " ".join(record.get("beneficiary_types") or []),
            " ".join(record.get("community_eligibility") or []),
            str(record.get("scheme_type") or ""),
        ]
    ).lower()

    cats: list[str] = []
    if any(k in text for k in ("women", "mahila", "swarnima", "girl", "mother", "shg", "self-help")):
        cats.append("cat-women")
    if any(k in text for k in ("scholarship", "student", "post-matric", "pre-matric", "tuition", "hostel", "overseas", "fellowship", "vidya", "ugc", "aicte", "nsp", "education", "school", "college", "university", "stipend")):
        cats.append("cat-students")
    if any(k in text for k in ("msme", "enterprise", "machinery", "sidbi", "credit guarantee", "working capital", "subsidy", "loan", "industrial", "manufacturing", "project funding", "prayaas", "business", "entrepreneur")):
        cats.append("cat-msme")
    if any(k in text for k in ("obc", "backward class", "bc-a", "bc-b", "bc-c", "bc-d", "bc-e", "ebc", "dnt", "nbcfdc", "yasasvi", "scheduled caste", "scheduled tribe", "sc/st", "minority", "social justice", "obmms")):
        cats.append("cat-community")
    if any(k in text for k in ("startup", "innovation", "birac", "bionest", "incubation", "seed fund", "commercialization", "deep-tech", "bio-ai", "bio ai", "patent", "r&d", "eyuva", "grand challenges")):
        cats.append("cat-startups")
    if any(k in text for k in ("farmer", "agriculture", "crop", "irrigation", "dairy", "fisheries", "horticulture", "nabard", "poultry", "fpo")):
        cats.append("cat-agriculture")
    if any(k in text for k in ("artisan", "weaver", "handloom", "handicraft", "toolkit", "vishwakarma", "craft")):
        cats.append("cat-artisans")
    if any(k in text for k in ("youth", "employment", "self-employment", "apprenticeship", "skill", "vocational", "livelihood")):
        cats.append("cat-youth")
    if any(k in text for k in ("disabilit", "divyang", "pwd", "handicapped", "assistive")):
        cats.append("cat-pwd")
    if any(k in text for k in ("renewable", "green hydrogen", "green finance", "solar", "healthcare", "housing", "senior citizen", "pension", "export", "beedi", "cine", "labour", "police", "armed forces")):
        cats.append("cat-other")

    if not cats:
        cats.append("cat-other")
    return list(dict.fromkeys(cats))


from app.schemes_dir.seeds import INDIA_STATES


# Authoritative lookup built from INDIA_STATES (28 States + 8 UTs + IN-ALL)
_VALID_STATE_CODES: set[str] = {code for code, _, _, _ in INDIA_STATES}

# Official/legacy ISO & postal code aliases -> canonical ISO 3166-2:IN code
_STATE_CODE_ALIASES: dict[str, str] = {
    "IN-TS": "IN-TG",
    "TS": "IN-TG",
    "TG": "IN-TG",
    "AP": "IN-AP",
    "AN": "IN-AN",
    "AR": "IN-AR",
    "AS": "IN-AS",
    "BR": "IN-BR",
    "CH": "IN-CH",
    "CG": "IN-CT",
    "IN-CG": "IN-CT",
    "CT": "IN-CT",
    "DN": "IN-DN",
    "DD": "IN-DN",
    "IN-DD": "IN-DN",
    "DNHDD": "IN-DN",
    "DL": "IN-DL",
    "GA": "IN-GA",
    "GJ": "IN-GJ",
    "HR": "IN-HR",
    "HP": "IN-HP",
    "JK": "IN-JK",
    "J&K": "IN-JK",
    "JH": "IN-JH",
    "KA": "IN-KA",
    "KL": "IN-KL",
    "LA": "IN-LA",
    "LD": "IN-LD",
    "MP": "IN-MP",
    "MH": "IN-MH",
    "MN": "IN-MN",
    "ML": "IN-ML",
    "MZ": "IN-MZ",
    "NL": "IN-NL",
    "OD": "IN-OR",
    "IN-OD": "IN-OR",
    "OR": "IN-OR",
    "PY": "IN-PY",
    "PB": "IN-PB",
    "RJ": "IN-RJ",
    "SK": "IN-SK",
    "TN": "IN-TN",
    "TR": "IN-TR",
    "UP": "IN-UP",
    "UK": "IN-UT",
    "IN-UK": "IN-UT",
    "UT": "IN-UT",
    "WB": "IN-WB",
}

# Common state/UT name variants -> canonical code
_STATE_NAME_VARIANTS: dict[str, str] = {
    "telangana state": "IN-TG",
    "andhra": "IN-AP",
    "ap obmms": "IN-AP",
    "andaman & nicobar": "IN-AN",
    "andaman and nicobar": "IN-AN",
    "andaman & nicobar islands": "IN-AN",
    "chhatisgarh": "IN-CT",
    "dadra & nagar haveli": "IN-DN",
    "dadra and nagar haveli": "IN-DN",
    "daman & diu": "IN-DN",
    "daman and diu": "IN-DN",
    "dadra & nagar haveli and daman & diu": "IN-DN",
    "nct of delhi": "IN-DL",
    "new delhi": "IN-DL",
    "jammu & kashmir": "IN-JK",
    "jammu kashmir": "IN-JK",
    "orissa": "IN-OR",
    "pondicherry": "IN-PY",
    "uttaranchal": "IN-UT",
    "tamilnadu": "IN-TN",
    "westbengal": "IN-WB",
    "uttarpradesh": "IN-UP",
    "madhyapradesh": "IN-MP",
    "himachalpradesh": "IN-HP",
    "arunachalpradesh": "IN-AR",
}

# Precompile word-boundary patterns from authoritative INDIA_STATES + variants (longest first)
def _build_state_patterns() -> list[tuple[re.Pattern[str], str]]:
    entries: list[tuple[str, str]] = []
    for code, name, kind, _ in INDIA_STATES:
        if kind == "national":
            continue
        entries.append((name.lower(), code))
    for variant, code in _STATE_NAME_VARIANTS.items():
        entries.append((variant.lower(), code))
    entries.sort(key=lambda x: len(x[0]), reverse=True)
    return [(re.compile(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", re.I), code) for phrase, code in entries]


_STATE_NAME_PATTERNS: list[tuple[re.Pattern[str], str]] = _build_state_patterns()
_NATIONAL_MARKERS = {"all india", "pan india", "pan_india", "national", "central", "central government", "india", "in-all"}


def _normalize_single_state_token(token: str) -> str | None:
    raw = (token or "").strip()
    if not raw:
        return None
    upper = raw.upper()
    if upper in _VALID_STATE_CODES:
        return upper
    if upper in _STATE_CODE_ALIASES:
        return _STATE_CODE_ALIASES[upper]
    low = re.sub(r"[_]+", " ", raw.lower()).strip()
    if low in _NATIONAL_MARKERS:
        return "IN-ALL"
    for pat, code in _STATE_NAME_PATTERNS:
        if pat.search(low):
            return code
    return None


def _extract_states_from_text(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    norm = re.sub(r"[_]+", " ", text)
    # Match explicit IN-XX codes first
    for m in re.finditer(r"\b(IN-[A-Z]{2,3})\b", norm.upper()):
        code = _normalize_single_state_token(m.group(1))
        if code and code != "IN-ALL" and code not in found:
            found.append(code)
    # Match full names and known variants using word boundaries
    for pat, code in _STATE_NAME_PATTERNS:
        if pat.search(norm) and code not in found:
            found.append(code)
    return found


def infer_state_codes(record: dict[str, Any]) -> tuple[str, list[str]]:
    """Maps geographic metadata to reusable India-wide state codes using authoritative INDIA_STATES.

    - Supports all 28 Indian States + 8 Union Territories (36 sub-national jurisdictions) + IN-ALL.
    - Preserves national schemes as ("national", ["IN-ALL"]) without falsely tagging states.
    - Supports multi-state schemes ("multi_state", [code1, code2, ...]).
    - Preserves district-level applicability ("district", [...]) when district_ids/district is set.
    """
    has_district = bool(record.get("district_ids") or record.get("district"))

    explicit_states = record.get("state_codes") or record.get("states") or []
    if isinstance(explicit_states, str):
        explicit_states = [p.strip() for p in re.split(r"[,;/]+", explicit_states) if p.strip()]
    if explicit_states:
        resolved: list[str] = []
        for tok in explicit_states:
            code = _normalize_single_state_token(str(tok))
            if code and code not in resolved:
                resolved.append(code)
        if resolved:
            if "IN-ALL" in resolved and len(resolved) == 1:
                return "national", ["IN-ALL"]
            resolved = [c for c in resolved if c != "IN-ALL"] or ["IN-ALL"]
            if resolved == ["IN-ALL"]:
                return "national", ["IN-ALL"]
            geo_level = record.get("geo_level") or (
                "district" if has_district else ("multi_state" if len(resolved) > 1 else "state")
            )
            return geo_level, resolved

    raw_state = (record.get("state") or "").strip()
    raw_scope = (record.get("geographical_scope") or "").strip()
    title = (record.get("name") or "").strip()

    # Check explicit state / geographical_scope fields first
    if raw_state:
        upper_raw = raw_state.upper()
        if upper_raw in _VALID_STATE_CODES or upper_raw in _STATE_CODE_ALIASES:
            direct_code = upper_raw if upper_raw in _VALID_STATE_CODES else _STATE_CODE_ALIASES[upper_raw]
            if direct_code != "IN-ALL":
                geo_level = "district" if has_district else "state"
                return geo_level, [direct_code]
        # Handle comma/slash/'and' separated multi-state strings in state field
        parts = [p.strip() for p in re.split(r"[,;/]|\band\b|\&", raw_state, flags=re.I) if p.strip()]
        from_parts: list[str] = []
        for part in parts:
            c = _normalize_single_state_token(part)
            if c and c not in from_parts:
                from_parts.append(c)
        # Also run phrase extraction on full raw_state (e.g. "Jammu and Kashmir", "Andaman and Nicobar Islands")
        from_full = _extract_states_from_text(raw_state)
        merged = list(dict.fromkeys([c for c in from_full + from_parts if c != "IN-ALL"]))
        if merged:
            geo_level = "district" if has_district else ("multi_state" if len(merged) > 1 else "state")
            return geo_level, merged
        if raw_state.lower() in _NATIONAL_MARKERS:
            # Explicit national state field — only override if title explicitly names regional states like J&K/Ladakh
            title_states = _extract_states_from_text(title)
            if title_states and raw_scope.lower() not in ("pan_india", "national"):
                return ("multi_state" if len(title_states) > 1 else "state"), title_states
            return "national", ["IN-ALL"]

    if raw_scope:
        scope_low = re.sub(r"[_]+", " ", raw_scope.lower()).strip()
        if scope_low in _NATIONAL_MARKERS:
            return "national", ["IN-ALL"]
        from_scope = _extract_states_from_text(raw_scope)
        if from_scope:
            geo_level = "district" if has_district else ("multi_state" if len(from_scope) > 1 else "state")
            return geo_level, from_scope

    # Fallback: infer from scheme title (strict word-boundary matching; never matches national schemes)
    from_title = _extract_states_from_text(title)
    if from_title:
        geo_level = "district" if has_district else ("multi_state" if len(from_title) > 1 else "state")
        return geo_level, from_title

    return "national", ["IN-ALL"]


def resolve_source_id(session: Session, record: dict[str, Any]) -> str | None:
    """Maps a record's source domain/hint to a registered DirectorySource."""
    url_hint = (record.get("official_website_url") or record.get("official_application_url") or "").lower()
    src_hint = (record.get("engine_source_id") or "").lower()
    if "scholarships.gov.in" in url_hint or "nsp" in src_hint:
        return "src-nsp-india"
    if "birac.nic.in" in url_hint or "birac" in src_hint:
        return "src-birac"
    if "nbcfdc.gov.in" in url_hint or "nbcfdc" in src_hint:
        return "src-nbcfdc"
    if "sidbi.in" in url_hint or "sidbi" in src_hint:
        return "src-sidbi"
    if "telanganaepass" in url_hint or "telangana" in src_hint:
        return "src-tg-epass"
    if "tsobmms" in url_hint:
        return "src-tg-bc-corp"
    if "jnanabhumi" in url_hint:
        return "src-ap-jnanabhumi"
    if "apobmms" in url_hint:
        return "src-ap-obmms"
    if "socialjustice.gov.in" in url_hint or "mosje" in src_hint:
        return "src-mosje"
    if "startupindia" in url_hint:
        return "src-startupindia"
    if "myscheme" in url_hint:
        return "src-myscheme"
    # fallback by domain lookup
    if url_hint:
        host = urlparse(url_hint).netloc.lower()
        found = session.scalars(select(DirectorySource).where(DirectorySource.official_domain == host)).first()
        if found:
            return found.id
    return None


def compute_application_and_verification_status(
    deadline: dt.date | None,
    raw_app_status: str | None,
    raw_verif_status: str | None,
    trust_tier: int,
    preserve_existing_status: str | None = None,
) -> tuple[str, str]:
    """Deterministically enforces real-time expiry so expired schemes never appear open."""
    today = dt.date.today()
    app_status = (raw_app_status or "open").lower()
    if app_status not in ("open", "closing_soon", "ongoing", "closed", "upcoming", "unknown"):
        app_status = "open"

    if deadline and deadline < today:
        return "closed", "expired"

    if deadline:
        days_left = (deadline - today).days
        if days_left <= 14:
            app_status = "closing_soon"
        elif app_status not in ("closed", "upcoming"):
            app_status = "open"
    elif app_status == "open":
        app_status = "ongoing"

    # Respect admin-curated terminal/published statuses on update
    if preserve_existing_status in ("published", "verified", "retired", "rejected"):
        return app_status, preserve_existing_status

    if raw_verif_status in ("published", "verified"):
        verif = "published" if trust_tier <= 4 else "needs_review"
    elif raw_verif_status in ("expired", "retired", "rejected", "needs_review", "update_required", "imported"):
        verif = raw_verif_status
    else:
        verif = "imported" if trust_tier > 2 else "needs_review"

    return app_status, verif


# --------------------------------------------------------------------------- Adapter Interface & Implementations
class BaseEngineAdapter(ABC):
    mode: str = "base"

    @abstractmethod
    def fetch_schemes(self, session: Session, *, since: dt.datetime | None = None) -> list[dict[str, Any]]:
        """Returns normalized raw scheme dicts from the Engine source."""


class LocalEngineAdapter(BaseEngineAdapter):
    """Reads genuine crawled & verified funding/scheme records from the local BECCI Engine tables."""
    mode = "local_engine"

    def fetch_schemes(self, session: Session, *, since: dt.datetime | None = None) -> list[dict[str, Any]]:
        stmt = select(Opportunity).where(
            Opportunity.category == "funding",
            Opportunity.is_fixture.is_(False),
        )
        if since:
            stmt = stmt.where(Opportunity.last_updated_at >= since)
        opps = session.scalars(stmt.order_by(Opportunity.first_discovered_at.desc())).all()
        out: list[dict[str, Any]] = []
        for opp in opps:
            sd: SchemeDetail | None = opp.scheme_detail
            name = (sd.scheme_name if sd and sd.scheme_name else opp.title) or opp.title
            if sd and sd.scheme_name and len(opp.title) > len(sd.scheme_name):
                name = opp.title

            docs = []
            for d in (opp.supporting_documents or []):
                if isinstance(d, dict) and d.get("url"):
                    docs.append({"title": d.get("title") or "Official Document", "url": d["url"]})
            if sd and sd.official_guideline_url and not any(x["url"] == sd.official_guideline_url for x in docs):
                docs.append({"title": "Official Guidelines", "url": sd.official_guideline_url})

            beneficiary_types = list(sd.beneficiary_categories or []) if sd else []
            if opp.beneficiary_type and opp.beneficiary_type not in beneficiary_types:
                beneficiary_types.append(opp.beneficiary_type)

            communities = list(sd.applicable_castes or []) if sd else []
            if not communities and opp.bc_relevance == "obc_bc_exclusive":
                communities = ["OBC", "BC", "EBC", "DNT"]

            raw_verif = "published" if opp.lifecycle_status == "published" else (
                "expired" if opp.lifecycle_status == "expired" else "needs_review"
            )
            scheme_type = (sd.benefit_type if sd and sd.benefit_type else opp.subcategory or "subsidy")
            if "scholarship" in name.lower():
                scheme_type = "scholarship"
            elif "fellowship" in name.lower():
                scheme_type = "fellowship"
            elif "loan" in name.lower():
                scheme_type = "loan"
            elif "grant" in name.lower() or "birac" in (opp.source_id or ""):
                scheme_type = "grant"

            out.append(
                {
                    "engine_record_id": f"engine:{opp.external_key or opp.id}",
                    "engine_source_id": opp.source_id,
                    "name": name,
                    "alternative_names": [sd.scheme_name] if (sd and sd.scheme_name and sd.scheme_name != name) else [],
                    "short_description": (opp.description or opp.benefits or f"Official government scheme issued by {opp.issuing_organisation or opp.publisher or 'Government Authority'}.")[:480],
                    "detailed_description": opp.description or opp.raw_text[:2000] if opp.raw_text else opp.description,
                    "objective": opp.benefits,
                    "scheme_type": scheme_type,
                    "state": opp.state,
                    "geographical_scope": sd.geographical_scope if sd else None,
                    "issuing_ministry": opp.issuing_organisation or (sd.government_department if sd else None),
                    "issuing_department": (sd.government_department if sd else opp.publisher) or opp.issuing_organisation,
                    "implementing_agency": opp.publisher or opp.issuing_organisation,
                    "official_website_url": opp.original_url,
                    "official_application_url": (sd.official_application_url if sd else None) or opp.application_url or opp.original_url,
                    "application_portal": urlparse((sd.official_application_url if sd else None) or opp.application_url or opp.original_url or "").netloc or None,
                    "official_guidelines_url": (sd.official_guideline_url if sd else None) or (docs[0]["url"] if docs else None),
                    "notification_url": opp.original_url,
                    "application_open_date": opp.opening_date.isoformat() if opp.opening_date else None,
                    "application_deadline": opp.deadline.isoformat() if opp.deadline else None,
                    "application_status": sd.application_status if sd else ("closed" if opp.lifecycle_status == "expired" else "open"),
                    "beneficiary_types": beneficiary_types,
                    "community_eligibility": communities,
                    "gender_eligibility": "Female" if any(k in name.lower() for k in ("mahila", "swarnima", "women", "girl")) else "All",
                    "age_eligibility": sd.age_limit if sd else None,
                    "income_eligibility": sd.income_limit if sd else None,
                    "education_eligibility": sd.education_requirement if sd else opp.qualification,
                    "business_type_eligibility": sd.business_eligibility if sd else None,
                    "geographic_eligibility": f"Domicile required: {sd.domicile_state}" if (sd and sd.domicile_required and sd.domicile_state) else ("All India" if not opp.state or opp.state == "National" else opp.state),
                    "eligibility_summary": opp.eligibility,
                    "financial_benefits": opp.financial_details or (sd.benefit_amount if sd else None),
                    "grant_amount": sd.benefit_amount if (sd and scheme_type in ("grant", "scholarship")) else None,
                    "required_documents": list(sd.required_documents or []) if sd else [],
                    "application_process": [opp.application_method] if opp.application_method else [],
                    "source_urls": list(dict.fromkeys([u for u in [opp.original_url, opp.application_url] if u])),
                    "source_published_at": opp.published_date.isoformat() if opp.published_date else None,
                    "last_crawled_at": opp.last_checked_at.isoformat() if opp.last_checked_at else None,
                    "last_verified_at": opp.verified_at.isoformat() if opp.verified_at else None,
                    "data_confidence": _confidence_float(opp.confidence),
                    "verification_status": raw_verif,
                    "documents": docs,
                    "is_featured": opp.featured or any(k in name.lower() for k in ("yasasvi", "vidyadharana", "prayaas", "epass", "obmms")),
                }
            )
        return out


class HttpEngineAdapter(BaseEngineAdapter):
    """Connects to remote BECCI Engine API via server-side env credentials (never exposed to browser)."""
    mode = "http_api"

    def fetch_schemes(self, session: Session, *, since: dt.datetime | None = None) -> list[dict[str, Any]]:
        s = get_settings()
        if not s.becci_engine_sync_enabled:
            raise RuntimeError("BECCI_ENGINE_SYNC_ENABLED is false")
        base = (s.becci_engine_api_base_url or "").rstrip("/")
        if not base:
            raise RuntimeError("BECCI_ENGINE_API_BASE_URL is not configured")

        headers: dict[str, str] = {"Accept": "application/json", "User-Agent": "BECCI-SchemesDirectory/1.0"}
        if s.becci_engine_api_key:
            headers["X-API-Key"] = s.becci_engine_api_key
            headers["Authorization"] = f"Bearer {s.becci_engine_api_key}"
        if s.becci_engine_api_secret:
            headers["X-API-Secret"] = s.becci_engine_api_secret

        params: dict[str, Any] = {"category": "funding", "limit": 100, "page": 1}
        if since:
            params["updated_after"] = since.isoformat()

        records: list[dict[str, Any]] = []
        with httpx.Client(timeout=20.0, headers=headers) as client:
            while True:
                resp = client.get(f"{base}/api/v1/opportunities", params=params)
                resp.raise_for_status()
                payload = resp.json()
                items = payload.get("items") or []
                for it in items:
                    sd = it.get("scheme_detail") or {}
                    records.append(
                        {
                            "engine_record_id": f"engine:{it.get('id')}",
                            "engine_source_id": it.get("source_id"),
                            "name": it.get("title"),
                            "short_description": it.get("description") or it.get("benefits") or "",
                            "detailed_description": it.get("description"),
                            "objective": it.get("benefits"),
                            "scheme_type": sd.get("benefit_type") or "subsidy",
                            "state": it.get("state"),
                            "geographical_scope": sd.get("geographical_scope"),
                            "issuing_ministry": it.get("issuing_organisation"),
                            "issuing_department": sd.get("government_department") or it.get("issuing_organisation"),
                            "official_website_url": it.get("original_url"),
                            "official_application_url": sd.get("official_application_url") or it.get("application_url") or it.get("original_url"),
                            "official_guidelines_url": sd.get("official_guideline_url"),
                            "application_open_date": it.get("opening_date"),
                            "application_deadline": it.get("deadline"),
                            "application_status": sd.get("application_status") or "open",
                            "beneficiary_types": sd.get("beneficiary_categories") or [],
                            "community_eligibility": sd.get("applicable_castes") or [],
                            "income_eligibility": sd.get("income_limit"),
                            "age_eligibility": sd.get("age_limit"),
                            "education_eligibility": sd.get("education_requirement"),
                            "business_type_eligibility": sd.get("business_eligibility"),
                            "eligibility_summary": it.get("eligibility"),
                            "financial_benefits": it.get("financial_details") or sd.get("benefit_amount"),
                            "required_documents": sd.get("required_documents") or [],
                            "source_urls": [u for u in [it.get("original_url"), it.get("application_url")] if u],
                            "source_published_at": it.get("published_date"),
                            "data_confidence": _confidence_float(it.get("confidence")),
                            "verification_status": "published" if it.get("lifecycle_status") == "published" else "needs_review",
                            "documents": it.get("supporting_documents") or [],
                        }
                    )
                if not payload.get("has_more") or len(items) == 0:
                    break
                params["page"] += 1
        return records


class MockEngineAdapter(BaseEngineAdapter):
    """Deterministic mock Engine adapter backed by real verified official scheme records for dev & tests."""
    mode = "mock_api"

    def __init__(self, fixture_records: list[dict[str, Any]] | None = None):
        self._fixtures = fixture_records

    def fetch_schemes(self, session: Session, *, since: dt.datetime | None = None) -> list[dict[str, Any]]:
        if self._fixtures is not None:
            return list(self._fixtures)
        future_dl = (dt.date.today() + dt.timedelta(days=45)).isoformat()
        return [
            {
                "engine_record_id": "mock-engine:nsp-pm-yasasvi-obc-2026",
                "engine_source_id": "nsp-scholarships",
                "name": "PM YASASVI Central Sector Scheme of Top Class Education in Schools for OBC, EBC and DNT Students",
                "short_description": "Central Sector merit scholarship providing financial assistance for tuition and hostel fees to OBC, EBC, and DNT students in top-class schools.",
                "detailed_description": "Implemented by the Department of Social Justice & Empowerment (Backward Classes) through National Scholarship Portal for Academic Year 2026-27.",
                "scheme_type": "scholarship",
                "state": "National",
                "geographical_scope": "pan_india",
                "issuing_ministry": "Ministry of Social Justice and Empowerment",
                "issuing_department": "Department of Social Justice & Empowerment (Backward Classes)",
                "official_website_url": "https://scholarships.gov.in/All-Scholarships",
                "official_application_url": "https://scholarships.gov.in/ApplicationForm/",
                "official_guidelines_url": "https://scholarships.gov.in/public/schemeGuidelines/3061_G.pdf",
                "application_deadline": future_dl,
                "application_status": "open",
                "beneficiary_types": ["students"],
                "community_eligibility": ["OBC", "EBC", "DNT"],
                "gender_eligibility": "All",
                "income_eligibility": "Up to ₹2,50,000 per annum",
                "education_eligibility": "Class 9 to Class 12 in identified Top Class Schools",
                "eligibility_summary": "OBC, EBC, and DNT students with annual parental income up to ₹2.50 Lakh studying in notified Top Class Schools.",
                "financial_benefits": "Up to ₹75,000/year (Class 9–10) and ₹1,25,000/year (Class 11–12) towards tuition, hostel, and academic charges.",
                "required_documents": ["OBC/EBC/DNT Caste Certificate", "Annual Income Certificate", "Aadhaar Card", "School Verification / Bonafide"],
                "source_urls": ["https://scholarships.gov.in/All-Scholarships"],
                "data_confidence": 0.96,
                "verification_status": "published",
                "is_featured": True,
            },
            {
                "engine_record_id": "mock-engine:tg-bc-economic-support-2026",
                "engine_source_id": "telangana-bc-welfare",
                "name": "Telangana BC Self-Employment & Microenterprise Financial Assistance (TGBCCFC)",
                "short_description": "State capital subsidy and bank-linked credit support for Backward Classes entrepreneurs and artisans in Telangana.",
                "detailed_description": "Administered by Telangana Backward Classes Cooperative Finance Corporation via TS-OBMMS for setting up microenterprises and livelihood units across all 33 Telangana districts.",
                "scheme_type": "subsidy",
                "state": "Telangana",
                "geographical_scope": "telangana",
                "issuing_ministry": "Government of Telangana",
                "issuing_department": "Telangana Backward Classes Welfare Department",
                "implementing_agency": "Telangana Backward Classes Cooperative Finance Corporation (TGBCCFC)",
                "official_website_url": "https://tsobmms.cgg.gov.in/",
                "official_application_url": "https://tsobmms.cgg.gov.in/",
                "application_deadline": future_dl,
                "application_status": "open",
                "beneficiary_types": ["entrepreneurs", "msme", "artisans"],
                "community_eligibility": ["BC-A", "BC-B", "BC-C", "BC-D", "BC-E"],
                "gender_eligibility": "All",
                "age_eligibility": "21 to 55 years",
                "income_eligibility": "Up to ₹2,00,000 (Urban) / ₹1,50,000 (Rural) per annum",
                "business_type_eligibility": "Microenterprise, Artisan unit, Self-employment unit in Telangana",
                "eligibility_summary": "Telangana domicile BC entrepreneurs aged 21–55 meeting state income criteria.",
                "financial_benefits": "State capital subsidy component as notified in official Telangana BC Welfare guidelines.",
                "required_documents": ["Telangana BC Caste Certificate (MeeSeva)", "Income Certificate", "Aadhaar Card", "Project Proposal"],
                "source_urls": ["https://tsobmms.cgg.gov.in/"],
                "data_confidence": 0.92,
                "verification_status": "published",
                "is_featured": True,
            },
            {
                "engine_record_id": "mock-engine:ap-ntr-videshi-vidyadharana-2026",
                "engine_source_id": "ap-bc-welfare",
                "name": "NTR Videshi Vidyadharana Overseas Scholarship Scheme for BC Students — Andhra Pradesh",
                "short_description": "Andhra Pradesh flagship overseas higher education financial assistance for BC & EBC students admitted to Top 200 QS World Ranked universities.",
                "detailed_description": "Provides tuition fee and travel support to meritorious Backward Classes students from Andhra Pradesh pursuing postgraduate and doctoral studies abroad via JnanaBhumi.",
                "scheme_type": "scholarship",
                "state": "Andhra Pradesh",
                "geographical_scope": "andhra_pradesh",
                "issuing_ministry": "Government of Andhra Pradesh",
                "issuing_department": "Backward Classes Welfare Department, Government of Andhra Pradesh",
                "official_website_url": "https://jnanabhumi.apcfss.in/",
                "official_application_url": "https://jnanabhumi.apcfss.in/",
                "application_deadline": future_dl,
                "application_status": "open",
                "beneficiary_types": ["students"],
                "community_eligibility": ["BC-A", "BC-B", "BC-C", "BC-D", "BC-E", "EBC"],
                "gender_eligibility": "All",
                "age_eligibility": "Below 35 years",
                "income_eligibility": "Up to ₹8,00,000 per annum",
                "education_eligibility": "Graduate admitted to Top 200 QS World Ranked foreign university",
                "eligibility_summary": "Andhra Pradesh native BC/EBC students aged under 35 with family income ≤ ₹8 Lakh.",
                "financial_benefits": "Up to ₹1.00 Crore for Top 100 QS universities / up to ₹50 Lakh for Top 101–200 QS universities.",
                "required_documents": ["AP Integrated Caste & Nativity Certificate", "Income Certificate", "Foreign University Admission Offer", "Passport & Visa"],
                "source_urls": ["https://jnanabhumi.apcfss.in/"],
                "data_confidence": 0.94,
                "verification_status": "published",
                "is_featured": True,
            },
        ]


# --------------------------------------------------------------------------- Core Idempotent Upsert Engine
def _snapshot_scheme(scheme: GovScheme) -> dict[str, Any]:
    return {
        "name": scheme.name,
        "short_description": scheme.short_description,
        "scheme_type": scheme.scheme_type,
        "geo_level": scheme.geo_level,
        "issuing_ministry": scheme.issuing_ministry,
        "issuing_department": scheme.issuing_department,
        "official_application_url": scheme.official_application_url,
        "application_deadline": scheme.application_deadline.isoformat() if scheme.application_deadline else None,
        "application_status": scheme.application_status,
        "verification_status": scheme.verification_status,
        "financial_benefits": scheme.financial_benefits,
        "eligibility_summary": scheme.eligibility_summary,
    }


def _unique_slug(session: Session, base_name: str, exclude_id: str | None = None) -> str:
    base = _slugify(base_name)
    candidate = base
    n = 2
    while True:
        existing = session.scalars(select(GovScheme).where(GovScheme.slug == candidate)).first()
        if not existing or existing.id == exclude_id:
            return candidate
        candidate = f"{base[:170]}-{n}"
        n += 1


def upsert_single_scheme(
    session: Session,
    record: dict[str, Any],
    *,
    actor: str = "engine_sync",
    download_remote_assets: bool = True,
    max_pdfs_per_scheme: int = 2,
) -> tuple[str, GovScheme, int]:
    """Idempotently inserts or updates one GovScheme, returning (action, scheme, assets_cached)."""
    name = sanitize_text(record.get("name"))
    if not name or len(name) < 4:
        raise ValueError("Scheme record missing valid 'name'")

    engine_record_id = (record.get("engine_record_id") or "").strip() or None
    issuing_ministry = sanitize_text(record.get("issuing_ministry")) or None
    issuing_department = sanitize_text(record.get("issuing_department")) or issuing_ministry or "Government Department"
    short_desc = sanitize_text(record.get("short_description")) or f"Official scheme notified by {issuing_department}."
    detailed_desc = sanitize_text(record.get("detailed_description")) or short_desc
    objective = sanitize_text(record.get("objective")) or None

    open_d = parse_date(str(record.get("application_open_date") or "")) if record.get("application_open_date") else None
    dl_d = parse_date(str(record.get("application_deadline") or "")) if record.get("application_deadline") else None
    pub_d = parse_date(str(record.get("source_published_at") or "")) if record.get("source_published_at") else None
    launch_d = parse_date(str(record.get("launch_date") or "")) if record.get("launch_date") else None

    source_id = record.get("source_id") or resolve_source_id(session, record)
    source_obj = session.get(DirectorySource, source_id) if source_id else None
    trust_tier = source_obj.trust_tier if source_obj else 3

    fp = _fingerprint(
        name,
        issuing_department,
        dl_d.isoformat() if dl_d else None,
        record.get("financial_benefits"),
    )

    # 1. Exact lookup by engine_record_id
    existing: GovScheme | None = None
    if engine_record_id:
        existing = session.scalars(select(GovScheme).where(GovScheme.engine_record_id == engine_record_id)).first()

    # 2. Fingerprint / near-duplicate lookup when engine_record_id differs
    is_dup_merge = False
    if not existing:
        existing = session.scalars(select(GovScheme).where(GovScheme.content_fingerprint == fp)).first()
        if existing:
            is_dup_merge = True
        else:
            # Fuzzy title match against same authority/geo to catch cross-source duplicates
            norm_title = _norm_key(name)
            candidates = session.scalars(select(GovScheme).where(GovScheme.verification_status != "rejected")).all()
            for cand in candidates:
                if fuzz.token_sort_ratio(norm_title, _norm_key(cand.name)) >= 93:
                    existing = cand
                    is_dup_merge = True
                    break

    app_status, verif_status = compute_application_and_verification_status(
        dl_d,
        record.get("application_status"),
        record.get("verification_status"),
        trust_tier,
        preserve_existing_status=existing.verification_status if existing else None,
    )

    income_str = sanitize_text(record.get("income_eligibility")) or None
    age_str = sanitize_text(record.get("age_eligibility")) or None
    age_min, age_max = _parse_age_bounds(age_str)
    income_inr = record.get("income_limit_inr") or _parse_income_inr(income_str)
    geo_level, state_codes = infer_state_codes(record)
    category_ids = record.get("category_ids") or infer_categories(record)

    assets_cached = 0

    if existing:
        existing.missing_from_last_sync = False
        existing.last_crawled_at = utcnow()
        if is_dup_merge:
            # Record provenance without creating a duplicate row
            urls = list(existing.source_urls or [])
            for u in (record.get("source_urls") or []):
                su = sanitize_url(u)
                if su and su not in urls:
                    urls.append(su)
            existing.source_urls = urls
            session.flush()
            return "duplicate", existing, 0

        before = _snapshot_scheme(existing)
        changed: list[str] = []

        updates: dict[str, Any] = {
            "name": name,
            "short_description": short_desc,
            "detailed_description": detailed_desc,
            "objective": objective or existing.objective,
            "issuing_ministry": issuing_ministry or existing.issuing_ministry,
            "issuing_department": issuing_department or existing.issuing_department,
            "official_website_url": sanitize_url(record.get("official_website_url")) or existing.official_website_url,
            "official_application_url": sanitize_url(record.get("official_application_url")) or existing.official_application_url,
            "official_guidelines_url": sanitize_url(record.get("official_guidelines_url")) or existing.official_guidelines_url,
            "application_open_date": open_d or existing.application_open_date,
            "application_deadline": dl_d if dl_d is not None else existing.application_deadline,
            "application_status": app_status,
            "verification_status": verif_status,
            "financial_benefits": sanitize_text(record.get("financial_benefits")) or existing.financial_benefits,
            "eligibility_summary": sanitize_text(record.get("eligibility_summary")) or existing.eligibility_summary,
            "income_eligibility": income_str or existing.income_eligibility,
            "income_limit_inr": income_inr if income_inr is not None else existing.income_limit_inr,
            "age_eligibility": age_str or existing.age_eligibility,
            "age_min": age_min if age_min is not None else existing.age_min,
            "age_max": age_max if age_max is not None else existing.age_max,
            "content_fingerprint": fp,
        }
        for k, v in updates.items():
            if getattr(existing, k) != v:
                setattr(existing, k, v)
                if k != "content_fingerprint":
                    changed.append(k)

        if not changed:
            session.flush()
            return "unchanged", existing, 0

        existing.updated_at = utcnow()
        next_ver = (max((v.version_number for v in existing.versions), default=0)) + 1
        session.add(
            SchemeVersion(
                scheme_id=existing.id,
                version_number=next_ver,
                actor=actor,
                change_summary=f"Updated fields: {', '.join(changed[:8])}",
                changed_fields=changed,
                snapshot=_snapshot_scheme(existing),
            )
        )
        session.flush()
        return "updated", existing, assets_cached

    # Create brand-new permanent GovScheme record
    scheme = GovScheme(
        id=new_id(),
        engine_record_id=engine_record_id,
        slug=_unique_slug(session, name),
        name=name,
        alternative_names=[sanitize_text(x) for x in (record.get("alternative_names") or []) if sanitize_text(x)],
        short_description=short_desc,
        detailed_description=detailed_desc,
        objective=objective,
        scheme_type=(record.get("scheme_type") or "subsidy")[:64],
        geo_level=geo_level,
        issuing_ministry=issuing_ministry,
        issuing_department=issuing_department,
        implementing_agency=sanitize_text(record.get("implementing_agency")) or issuing_department,
        official_website_url=sanitize_url(record.get("official_website_url")),
        official_application_url=sanitize_url(record.get("official_application_url")),
        application_portal=sanitize_text(record.get("application_portal")) or None,
        official_guidelines_url=sanitize_url(record.get("official_guidelines_url")),
        notification_url=sanitize_url(record.get("notification_url")),
        launch_date=launch_d,
        application_open_date=open_d,
        application_deadline=dl_d,
        application_status=app_status,
        beneficiary_types=[sanitize_text(x).lower() for x in (record.get("beneficiary_types") or []) if sanitize_text(x)],
        community_eligibility=[sanitize_text(x) for x in (record.get("community_eligibility") or []) if sanitize_text(x)],
        gender_eligibility=sanitize_text(record.get("gender_eligibility")) or "All",
        age_eligibility=age_str,
        age_min=age_min,
        age_max=age_max,
        income_eligibility=income_str,
        income_limit_inr=income_inr,
        education_eligibility=sanitize_text(record.get("education_eligibility")) or None,
        business_type_eligibility=sanitize_text(record.get("business_type_eligibility")) or None,
        enterprise_size=sanitize_text(record.get("enterprise_size")) or None,
        geographic_eligibility=sanitize_text(record.get("geographic_eligibility")) or None,
        eligibility_summary=sanitize_text(record.get("eligibility_summary")) or None,
        financial_benefits=sanitize_text(record.get("financial_benefits")) or None,
        subsidy_amount_or_pct=sanitize_text(record.get("subsidy_amount_or_pct")) or None,
        loan_amount=sanitize_text(record.get("loan_amount")) or None,
        interest_rate=sanitize_text(record.get("interest_rate")) or None,
        grant_amount=sanitize_text(record.get("grant_amount")) or None,
        contribution_margin=sanitize_text(record.get("contribution_margin")) or None,
        required_documents=[sanitize_text(x) for x in (record.get("required_documents") or []) if sanitize_text(x)],
        application_process=[sanitize_text(x) for x in (record.get("application_process") or []) if sanitize_text(x)],
        selection_process=sanitize_text(record.get("selection_process")) or None,
        contact_info=record.get("contact_info") if isinstance(record.get("contact_info"), dict) else {},
        faqs=record.get("faqs") if isinstance(record.get("faqs"), list) else [],
        source_id=source_id,
        source_urls=[u for u in (sanitize_url(x) for x in (record.get("source_urls") or [])) if u],
        source_published_at=pub_d,
        last_verified_at=utcnow() if verif_status in ("verified", "published") else None,
        last_crawled_at=utcnow(),
        data_confidence=_confidence_float(record.get("data_confidence")),
        verification_status=verif_status,
        is_featured=bool(record.get("is_featured", False)),
        content_fingerprint=fp,
    )
    session.add(scheme)
    session.flush()

    # Link multi-categories
    for idx, cid in enumerate(category_ids):
        if session.get(SchemeCategory, cid):
            session.add(GovSchemeCategoryLink(scheme_id=scheme.id, category_id=cid, is_primary=(idx == 0)))

    # Link multi-state / district geography
    district_ids = record.get("district_ids") or []
    for sc in state_codes:
        if session.get(GeoState, sc):
            if district_ids:
                for did in district_ids:
                    if session.get(GeoDistrict, did):
                        session.add(GovSchemeGeoLink(scheme_id=scheme.id, state_code=sc, district_id=did))
            else:
                session.add(GovSchemeGeoLink(scheme_id=scheme.id, state_code=sc, district_id=None))

    # Version 1 snapshot
    session.add(
        SchemeVersion(
            scheme_id=scheme.id,
            version_number=1,
            actor=actor,
            change_summary="Initial permanent scheme record created",
            changed_fields=["created"],
            snapshot=_snapshot_scheme(scheme),
        )
    )

    # Permanent local emblem (neutral institutional emblem so it always works offline)
    state_label = "TELANGANA" if "IN-TG" in state_codes else ("ANDHRA PRADESH" if "IN-AP" in state_codes else "GOVT OF INDIA")
    ensure_scheme_emblem(session, scheme.id, issuing_department, state_label)
    assets_cached += 1

    # Download & permanently cache official PDF guidelines when available
    if download_remote_assets:
        pdfs_downloaded = 0
        for doc in (record.get("documents") or []):
            if pdfs_downloaded >= max_pdfs_per_scheme:
                break
            doc_url = doc.get("url") if isinstance(doc, dict) else None
            doc_title = (doc.get("title") if isinstance(doc, dict) else None) or "Official Scheme Guideline"
            if doc_url and ".pdf" in doc_url.lower():
                stored = download_and_store_remote_asset(
                    session,
                    scheme_id=scheme.id,
                    url=doc_url,
                    asset_type="guideline_pdf",
                    title=doc_title,
                    source_attribution=issuing_department,
                )
                if stored:
                    pdfs_downloaded += 1
                    assets_cached += 1

    session.flush()
    return "created", scheme, assets_cached


def run_engine_sync(
    session: Session,
    *,
    adapter: BaseEngineAdapter | None = None,
    adapter_mode: str = "local_engine",
    sync_mode: str = "full",
    triggered_by: str = "system",
    download_remote_assets: bool = True,
    max_total_remote_pdfs: int = 25,
    custom_records: list[dict[str, Any]] | None = None,
) -> SchemeImportJob:
    """Executes an auditable, idempotent Engine sync with checkpoints and dead-letter failure tracking."""
    if adapter is None:
        if adapter_mode == "http_api":
            adapter = HttpEngineAdapter()
        elif adapter_mode == "mock_api":
            adapter = MockEngineAdapter(fixture_records=custom_records)
        else:
            adapter = LocalEngineAdapter()

    job = SchemeImportJob(
        id=new_id(),
        adapter_mode=adapter.mode if custom_records is None else "export_json",
        sync_mode=sync_mode,
        triggered_by=triggered_by,
        status="running",
        started_at=utcnow(),
    )
    session.add(job)
    session.flush()

    seen_engine_ids: set[str] = set()
    total_pdfs_cached = 0

    try:
        records = custom_records if custom_records is not None else adapter.fetch_schemes(session)
        job.records_fetched = len(records)

        for idx, rec in enumerate(records):
            try:
                can_dl = download_remote_assets and (total_pdfs_cached < max_total_remote_pdfs)
                action, saved, cached = upsert_single_scheme(
                    session,
                    rec,
                    actor=f"sync:{job.adapter_mode}",
                    download_remote_assets=can_dl,
                    max_pdfs_per_scheme=1,
                )
                if saved.engine_record_id:
                    seen_engine_ids.add(saved.engine_record_id)
                if action == "created":
                    job.records_created += 1
                elif action == "updated":
                    job.records_updated += 1
                elif action == "duplicate":
                    job.records_duplicates += 1
                else:
                    job.records_unchanged += 1
                job.assets_cached += cached
                if cached > 1:
                    total_pdfs_cached += (cached - 1)
                job.checkpoint_cursor = f"idx:{idx + 1}"
            except Exception as item_exc:
                job.records_failed += 1
                session.add(
                    SchemeImportFailure(
                        id=new_id(),
                        job_id=job.id,
                        engine_record_id=str(rec.get("engine_record_id") or "")[:160] or None,
                        raw_payload=rec if isinstance(rec, dict) else {"raw": str(rec)},
                        error_message=str(item_exc)[:1000],
                    )
                )

        # Safe reconciliation on full sync: flag missing records WITHOUT deleting them
        if sync_mode == "full" and seen_engine_ids:
            all_engine_linked = session.scalars(
                select(GovScheme).where(GovScheme.engine_record_id.is_not(None))
            ).all()
            for sc in all_engine_linked:
                if sc.engine_record_id and sc.engine_record_id.startswith("engine:") and sc.engine_record_id not in seen_engine_ids:
                    sc.missing_from_last_sync = True

        # Update source sync timestamps
        now = utcnow()
        for src in session.scalars(select(DirectorySource).where(DirectorySource.active.is_(True))).all():
            src.last_synced_at = now

        job.status = "completed_with_errors" if job.records_failed > 0 else "completed"
        job.finished_at = utcnow()
        session.add(
            AuditLog(
                actor=triggered_by,
                action="scheme_directory_sync",
                target_type="scheme_import_job",
                target_id=job.id,
                detail={
                    "adapter_mode": job.adapter_mode,
                    "fetched": job.records_fetched,
                    "created": job.records_created,
                    "updated": job.records_updated,
                    "duplicates": job.records_duplicates,
                    "failed": job.records_failed,
                    "assets_cached": job.assets_cached,
                },
            )
        )
        session.commit()
        return job
    except Exception as exc:
        job.status = "failed"
        job.error_message = str(exc)[:1000]
        job.finished_at = utcnow()
        session.commit()
        return job


def retry_import_failure(session: Session, failure_id: str, *, actor: str = "admin") -> tuple[bool, str, GovScheme | None]:
    """Safely retries a failed import record from the dead-letter table."""
    failure = session.get(SchemeImportFailure, failure_id)
    if not failure:
        raise ValueError("Import failure record not found")
    failure.retry_count += 1
    try:
        action, scheme, _ = upsert_single_scheme(
            session,
            failure.raw_payload,
            actor=f"retry:{actor}",
            download_remote_assets=False,
        )
        failure.resolved = True
        failure.resolved_at = utcnow()
        session.add(
            AuditLog(
                actor=actor,
                action="retry_scheme_import_failure",
                target_type="scheme_import_failure",
                target_id=failure.id,
                detail={"action": action, "scheme_id": scheme.id},
            )
        )
        session.commit()
        return True, f"Retry succeeded ({action})", scheme
    except Exception as exc:
        failure.error_message = str(exc)[:1000]
        session.commit()
        return False, str(exc), None
