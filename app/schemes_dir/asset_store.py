"""Permanent server-side asset & PDF storage for BECCI Government Schemes Directory.

Guarantees that official scheme PDFs, guidelines, notifications, and emblems remain locally
cached and independently downloadable even when the BECCI Engine or original source portal is offline.
"""
from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import new_id, utcnow
from app.schemes_dir.models import SchemeAsset

ALLOWED_MIME_TYPES: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}

MAX_ASSET_BYTES = 15 * 1024 * 1024  # 15 MB


def get_assets_root() -> Path:
    root = Path(get_settings().scheme_assets_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root


def sanitize_text(value: str | None) -> str:
    """Strips dangerous HTML/script tags from crawled text while preserving clean punctuation."""
    if not value:
        return ""
    cleaned = re.sub(r"<script[^>]*>.*?</script>", " ", value, flags=re.I | re.S)
    cleaned = re.sub(r"<style[^>]*>.*?</style>", " ", cleaned, flags=re.I | re.S)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def sanitize_url(url: str | None) -> str | None:
    """Validates external URLs, rejecting javascript:/data:/file: schemes."""
    if not url:
        return None
    u = url.strip()
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return u


def _validate_magic_bytes(data: bytes, mime_type: str) -> bool:
    if not data or len(data) > MAX_ASSET_BYTES:
        return False
    if mime_type == "application/pdf":
        return data[:5] == b"%PDF-"
    if mime_type == "image/png":
        return data[:8] == b"\x89PNG\r\n\x1a\n"
    if mime_type == "image/jpeg":
        return data[:3] == b"\xff\xd8\xff"
    if mime_type == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if mime_type == "image/svg+xml":
        head = data[:512].decode("utf-8", errors="ignore").lower()
        # Reject inline script tags inside SVG
        if "<script" in head or "onload=" in head or "javascript:" in head:
            return False
        return "<svg" in head
    return False


def store_asset_bytes(
    session: Session,
    *,
    scheme_id: str,
    asset_type: str,
    title: str,
    data: bytes,
    mime_type: str,
    original_source_url: str | None = None,
    source_attribution: str | None = None,
    license_status: str = "official_public_document",
    is_placeholder: bool = False,
) -> SchemeAsset:
    """Validates, SHA-256 hashes, writes permanently to disk, and registers a SchemeAsset."""
    norm_mime = mime_type.split(";")[0].strip().lower()
    if norm_mime not in ALLOWED_MIME_TYPES:
        raise ValueError(f"Unsupported asset MIME type: {norm_mime}")
    if len(data) > MAX_ASSET_BYTES:
        raise ValueError(f"Asset exceeds maximum allowed size ({MAX_ASSET_BYTES} bytes)")
    if not _validate_magic_bytes(data, norm_mime):
        raise ValueError(f"File signature validation failed for {norm_mime}")

    digest = hashlib.sha256(data).hexdigest()

    # Check if identical asset already stored for this scheme
    existing = session.scalars(
        select(SchemeAsset).where(
            SchemeAsset.scheme_id == scheme_id,
            SchemeAsset.sha256_checksum == digest,
        )
    ).first()
    if existing:
        existing.last_checked_at = utcnow()
        return existing

    ext = ALLOWED_MIME_TYPES[norm_mime]
    storage_key = f"{digest[:24]}{ext}"
    dest = get_assets_root() / storage_key
    if not dest.exists():
        dest.write_bytes(data)

    asset = SchemeAsset(
        id=new_id(),
        scheme_id=scheme_id,
        asset_type=asset_type,
        title=sanitize_text(title)[:250] or "Official Document",
        original_source_url=sanitize_url(original_source_url),
        storage_key=storage_key,
        mime_type=norm_mime,
        file_size=len(data),
        sha256_checksum=digest,
        source_attribution=sanitize_text(source_attribution)[:250] if source_attribution else None,
        license_status=license_status,
        is_placeholder=is_placeholder,
        downloaded_at=utcnow(),
        last_checked_at=utcnow(),
    )
    session.add(asset)
    session.flush()
    return asset


def generate_neutral_emblem_svg(authority_name: str, state_label: str) -> bytes:
    """Creates a clean, neutral BECCI-palette SVG emblem placeholder (never copies unrelated logos)."""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", authority_name or "GOV") if w]
    initials = "".join(w[0].upper() for w in words[:3]) or "GOV"
    safe_initials = html.escape(initials[:3])
    safe_sub = html.escape((state_label or "INDIA")[:18].upper())
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">'
        '<rect width="128" height="128" rx="18" fill="#081A30"/>'
        '<rect x="6" y="6" width="116" height="116" rx="14" fill="none" stroke="#C6A15B" stroke-width="2" opacity="0.7"/>'
        f'<text x="64" y="68" text-anchor="middle" fill="#FFFFFF" font-family="system-ui,sans-serif" font-size="34" font-weight="700" letter-spacing="2">{safe_initials}</text>'
        f'<text x="64" y="96" text-anchor="middle" fill="#C6A15B" font-family="system-ui,sans-serif" font-size="10" font-weight="600" letter-spacing="1.2">{safe_sub}</text>'
        "</svg>"
    )
    return svg.encode("utf-8")


def ensure_scheme_emblem(session: Session, scheme_id: str, authority_name: str, state_label: str) -> SchemeAsset:
    """Ensures every scheme has a permanent locally stored emblem (neutral placeholder if no licensed official logo)."""
    existing = session.scalars(
        select(SchemeAsset).where(SchemeAsset.scheme_id == scheme_id, SchemeAsset.asset_type == "logo")
    ).first()
    if existing:
        return existing

    svg_bytes = generate_neutral_emblem_svg(authority_name, state_label)
    return store_asset_bytes(
        session,
        scheme_id=scheme_id,
        asset_type="logo",
        title=f"{authority_name} — Neutral Institutional Emblem",
        data=svg_bytes,
        mime_type="image/svg+xml",
        original_source_url=None,
        source_attribution="BECCI Neutral Placeholder Emblem (Official department copyright respected)",
        license_status="becci_neutral_placeholder",
        is_placeholder=True,
    )


def download_and_store_remote_asset(
    session: Session,
    *,
    scheme_id: str,
    url: str,
    asset_type: str = "guideline_pdf",
    title: str = "Official Scheme Guidelines",
    source_attribution: str | None = None,
    timeout: float = 12.0,
) -> SchemeAsset | None:
    """Downloads a verified remote PDF/image and stores it permanently on local disk."""
    safe_u = sanitize_url(url)
    if not safe_u:
        return None
    # Skip if already cached for this scheme + source URL
    existing = session.scalars(
        select(SchemeAsset).where(
            SchemeAsset.scheme_id == scheme_id,
            SchemeAsset.original_source_url == safe_u,
        )
    ).first()
    if existing and (get_assets_root() / existing.storage_key).exists():
        existing.last_checked_at = utcnow()
        return existing

    try:
        headers = {"User-Agent": "BECCI-SchemesDirectory/1.0 (+https://member.becci.in)"}
        with httpx.Client(timeout=timeout, follow_redirects=True, verify=False, headers=headers) as client:
            resp = client.get(safe_u)
            if resp.status_code != 200 or not resp.content:
                return None
            if len(resp.content) > MAX_ASSET_BYTES:
                return None
            ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            if resp.content[:5] == b"%PDF-":
                ct = "application/pdf"
            elif ct not in ALLOWED_MIME_TYPES:
                return None
            return store_asset_bytes(
                session,
                scheme_id=scheme_id,
                asset_type=asset_type,
                title=title,
                data=resp.content,
                mime_type=ct,
                original_source_url=safe_u,
                source_attribution=source_attribution or f"Official source: {urlparse(safe_u).netloc}",
                license_status="official_public_document",
                is_placeholder=False,
            )
    except Exception:
        return None


def resolve_asset_file_path(asset: SchemeAsset) -> Path | None:
    """Safely resolves a permanent asset path inside data/scheme_assets/ without path traversal."""
    root = get_assets_root().resolve()
    candidate = (root / Path(asset.storage_key).name).resolve()
    if candidate.parent != root or not candidate.exists():
        return None
    return candidate
