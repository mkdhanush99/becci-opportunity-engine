"""AGENT 02 - FUNDING SCOUT: discovers official MSME, OBC, and startup funding/subsidy programmes.

Tested against live public sources:
* nbcfdc_schemes - NBCFDC Individual & Group Loan Schemes (Ministry of Social Justice & Empowerment)
* sidbi_schemes  - SIDBI MSME Loan & Credit Schemes (sitemap & direct scheme pages)
"""
from __future__ import annotations

import re
from app.agents.base import AgentConfig, BaseAgent, ScanContext
from app.models import Source
from app.pipeline.extraction import (
    Claim,
    ExtractedItem,
    clean_text,
    parse_date,
    soup_of,
    visible_text,
)
from app.security.urls import safe_link


def nbcfdc_schemes(source: Source, ctx: ScanContext) -> list[ExtractedItem]:
    """Extract official loan schemes from NBCFDC portal."""
    res = ctx.http.get(source.url)
    html = res.text
    ctx.capture(source.url, res.final_url, "http", res.status, visible_text(html))
    s = soup_of(html)

    # Locate scheme links from main or menu
    scheme_urls = []
    for a in s.find_all("a", href=True):
        href = a["href"]
        text = clean_text(a.get_text(" ", strip=True))
        if any(k in href.lower() for k in ["individual-loan-scheme", "group-loan-scheme", "other-schemes"]):
            u = safe_link(href, res.final_url)
            if u and u not in scheme_urls:
                scheme_urls.append(u)

    ctx.step("nbcfdc.scheme_links_found", count=len(scheme_urls))
    items: list[ExtractedItem] = []

    for scheme_url in scheme_urls[:source.config.get("max_subpages", 5)]:
        try:
            page_res = ctx.http.get(scheme_url)
            page_soup = soup_of(page_res.text)
            content_area = page_soup.find("div", class_="region-content") or page_soup.find("article") or page_soup
            title_node = content_area.find(
                lambda tag: tag.name in ["h1", "h2", "h3", "h4"] and "visually-hidden" not in tag.get("class", [])
            )
            title = clean_text(title_node.get_text(" ", strip=True)) if title_node else "NBCFDC Loan Scheme"
            body_text = clean_text(page_soup.get_text(" ", strip=True))
            ctx.capture(scheme_url, page_res.final_url, "http", page_res.status, body_text[:200000])

            fields = {}
            claims = [
                Claim("title", title, title),
                Claim("issuing_organisation", "National Backward Classes Finance & Development Corporation (NBCFDC)",
                      "NBCFDC (A Govt. of India Undertaking)")
            ]

            # Extract eligibility
            elig_m = re.search(r"Eligibility[:\s]+(.*?)(?:Salient Features|Pattern of Finance|Rate of Interest|$)", body_text, re.I)
            if elig_m:
                elig_txt = elig_m.group(1).strip()[:500]
                fields["eligibility"] = elig_txt
                claims.append(Claim("eligibility", elig_txt, elig_m.group(0)[:300]))

            # Extract financial limits
            fin_m = re.search(r"(Maximum loan limit\s*:[^.\n]+|Rate of Interest[^.\n]+)", body_text, re.I)
            if fin_m:
                fin_txt = fin_m.group(0).strip()[:300]
                fields["financial_details"] = fin_txt
                claims.append(Claim("financial_details", fin_txt, fin_m.group(0)[:200]))

            item = ExtractedItem(
                external_key=f"nbcfdc:{scheme_url.rstrip('/').split('/')[-1]}",
                title=title,
                original_url=scheme_url,
                raw_text=body_text[:10000],
                fields=fields,
                claims=claims,
                subcategory="credit_linked_scheme",
            )
            items.append(item)
            ctx.step("nbcfdc.scheme_extracted", title=title, url=scheme_url)
        except Exception as e:
            ctx.step("nbcfdc.scheme_error", url=scheme_url, error=str(e)[:200])

    return items


def sidbi_schemes(source: Source, ctx: ScanContext) -> list[ExtractedItem]:
    """Extract official MSME financing products from SIDBI."""
    res = ctx.http.get(source.url)
    xml_text = res.text
    ctx.capture(source.url, res.final_url, "http", res.status, xml_text[:50000])

    # Find relevant scheme URLs from sitemap
    locs = re.findall(r"<loc>([^<]+)</loc>", xml_text)
    scheme_targets = [
        u for u in locs if any(k in u for k in ["machinery-loan", "project-funding", "green-finance", "prayaas"])
    ]
    ctx.step("sidbi.sitemap_filtered", count=len(scheme_targets))

    items: list[ExtractedItem] = []
    for s_url in scheme_targets[:source.config.get("max_subpages", 4)]:
        try:
            p_res = ctx.http.get(s_url)
            p_soup = soup_of(p_res.text)
            h1 = p_soup.find("h1")
            meta_title = p_soup.find("title")
            raw_title = (h1.get_text(strip=True) if h1 else
                         clean_text(meta_title.get_text(strip=True)) if meta_title else s_url.split("/")[-1])
            title = re.sub(r"-\s*Small Industries Development Bank of India.*", "", raw_title, flags=re.I).strip(" -")
            if not title:
                title = f"SIDBI {s_url.split('/')[-1].replace('-', ' ').title()}"

            body_text = clean_text(p_soup.get_text(" ", strip=True))
            ctx.capture(s_url, p_res.final_url, "http", p_res.status, body_text[:200000])

            fields = {"financial_details": "Direct MSME financial assistance as notified by SIDBI"}
            claims = [
                Claim("title", title, raw_title),
                Claim("issuing_organisation", "Small Industries Development Bank of India (SIDBI)", "SIDBI")
            ]

            item = ExtractedItem(
                external_key=f"sidbi:{s_url.rstrip('/').split('/')[-1]}",
                title=title,
                original_url=s_url,
                raw_text=body_text[:10000],
                fields=fields,
                claims=claims,
                subcategory="msme_support"
            )
            items.append(item)
            ctx.step("sidbi.scheme_extracted", title=title, url=s_url)
        except Exception as e:
            ctx.step("sidbi.scheme_error", url=s_url, error=str(e)[:200])

    return items


def nsp_scholarships(source: Source, ctx: ScanContext) -> list[ExtractedItem]:
    """Discovers live Central & State Scholarship Schemes from National Scholarship Portal (scholarships.gov.in)."""
    res = ctx.http.get(source.url)
    html = res.text
    ctx.capture(source.url, res.final_url, "http", res.status, visible_text(html)[:150_000])
    s = soup_of(html)
    items: list[ExtractedItem] = []
    seen_keys: set[str] = set()
    skip_headers = {"students", "institute", "officers", "public", "about nsp"}

    for acc in s.select(".accordion-item"):
        header_el = acc.select_one(".accordion-header button, .accordion-header")
        ministry = clean_text(header_el.get_text(" ", strip=True)) if header_el else ""
        if not ministry or ministry.lower() in skip_headers:
            continue

        body = acc.select_one(".accordion-body")
        if not body:
            continue

        for row in body.select(".row"):
            h6 = row.find("h6")
            if not h6:
                continue
            title = clean_text(h6.get_text(" ", strip=True))
            if not title or len(title) < 10:
                continue

            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:72]
            if slug in seen_keys:
                continue
            seen_keys.add(slug)

            spans = [clean_text(sp.get_text(" ", strip=True)) for sp in row.find_all("span")]
            open_raw = ""
            close_raw = ""
            is_closed_badge = False
            for sp in spans:
                m_open = re.search(r"Open\s+from\s*:\s*([0-9-]+)", sp, re.I)
                if m_open:
                    open_raw = m_open.group(1)
                m_close = re.search(r"Student\s+Application\s+(?:Open\s+till|Closed\s+on)\s*:\s*([0-9-]+)", sp, re.I)
                if m_close:
                    close_raw = m_close.group(1)
                    if "closed on" in sp.lower():
                        is_closed_badge = True

            open_d = parse_date(open_raw)
            close_d = parse_date(close_raw)

            spec_url = None
            docs: list[dict] = []
            for a in row.find_all("a", href=True):
                href = a["href"].strip()
                label = clean_text(a.get_text(" ", strip=True))
                if href and href.lower() != "null" and "not_available" not in href.lower():
                    full_u = safe_link(href, res.final_url)
                    if full_u:
                        docs.append({"title": label or "Scheme Guideline", "url": full_u})
                        if "spec" in label.lower() and not spec_url:
                            spec_url = full_u

            obc_text = f"{ministry} {title}".lower()
            is_obc = any(k in obc_text for k in ("obc", "backward classes", "ebc", "dnt", "yasasvi"))
            bc_rel = "obc_bc_exclusive" if is_obc else "general"

            fields: dict = {
                "issuing_organisation": ministry,
                "state": "National",
                "location_type": "national",
                "industry": "Education and training",
                "bc_relevance": bc_rel,
                "beneficiary_type": "Students (OBC / EBC / DNT)" if is_obc else "Students (Merit / Welfare)",
                "eligibility": f"Notified by {ministry} on National Scholarship Portal (Academic Year 2026-27). Refer to official NSP scheme specifications.",
                "financial_details": "Direct Benefit Transfer (DBT) scholarship assistance via PFMS / National Scholarship Portal.",
                "application_method": "Online One-Time Registration (OTR) & Application via scholarships.gov.in",
            }
            if open_d:
                fields["published_date"] = open_d.isoformat()
                fields["opening_date"] = open_d.isoformat()
            if close_d:
                fields["deadline"] = close_d.isoformat()

            claims = [
                Claim("title", title, f"NSP Scheme: {title}"),
                Claim("issuing_organisation", ministry, f"Ministry / Department: {ministry}"),
            ]
            if open_d:
                claims.append(Claim("opening_date", open_d.isoformat(), f"Scheme Open from: {open_raw}"))
            if close_d:
                claims.append(Claim("deadline", close_d.isoformat(), f"Student Application {'Closed on' if is_closed_badge else 'Open till'}: {close_raw}"))

            raw_text = f"National Scholarship Portal (2026-27) | {ministry} | {title} | " + " | ".join(spans)
            items.append(
                ExtractedItem(
                    external_key=f"nsp-2026:{slug}",
                    title=title,
                    original_url=spec_url or res.final_url,
                    application_url="https://scholarships.gov.in/ApplicationForm/",
                    raw_text=raw_text[:8000],
                    fields=fields,
                    claims=claims,
                    documents=docs,
                    subcategory="scholarship",
                )
            )

    ctx.step("nsp.scholarships_parsed", count=len(items))
    return items


def birac_grants(source: Source, ctx: ScanContext) -> list[ExtractedItem]:
    """Discovers official startup, biotech, and innovation grant Calls for Proposals from DBT-BIRAC."""
    res = ctx.http.get(source.url)
    html = res.text
    ctx.capture(source.url, res.final_url, "http", res.status, visible_text(html)[:150_000])
    s = soup_of(html)
    items: list[ExtractedItem] = []
    seen_ids: set[str] = set()
    max_items = int(source.config.get("max_items", 25))
    current_section = "Current Call"

    for tr in s.select("table tr"):
        hdr_txt = clean_text(tr.get_text(" ", strip=True))
        if "previous calls" in hdr_txt.lower():
            current_section = "Recent Call"
            continue
        if "current calls" in hdr_txt.lower():
            current_section = "Current Call"
            continue

        tds = tr.find_all("td")
        if len(tds) < 2:
            continue
        title = clean_text(tds[1].get_text(" ", strip=True))
        if not title or len(title) < 15:
            continue
        a = tds[1].find("a", href=True)
        href = a["href"] if a else ""
        detail_url = safe_link(href, res.final_url) or res.final_url
        m_id = re.search(r"id=(\d+)", href, re.I)
        cid = m_id.group(1) if m_id else re.sub(r"[^a-z0-9]+", "-", title.lower())[:50]
        if cid in seen_ids:
            continue
        seen_ids.add(cid)

        dl_date = parse_date(title)
        fields: dict = {
            "issuing_organisation": "Biotechnology Industry Research Assistance Council (BIRAC) — Dept. of Biotechnology, Govt. of India",
            "state": "National",
            "location_type": "national",
            "industry": "Biotech, DeepTech, Startups & R&D",
            "beneficiary_type": "Startups, Incubators, MSMEs & Research Institutions",
            "eligibility": "Indian startups, MSMEs, academic incubators, and research organizations as notified in official BIRAC Call for Proposals.",
            "financial_details": "Grant-in-aid / Seed Funding / Innovation Fellowship as specified in the official BIRAC CFP document.",
            "application_method": "Online proposal submission via official BIRAC portal (birac.nic.in)",
        }
        if dl_date:
            fields["deadline"] = dl_date.isoformat()

        claims = [
            Claim("title", title, f"BIRAC {current_section}: {title}"),
            Claim("issuing_organisation", "BIRAC — Department of Biotechnology, Govt. of India", "BIRAC Call For Proposals"),
        ]
        if dl_date:
            claims.append(Claim("deadline", dl_date.isoformat(), f"Deadline noted in CFP title: {title}"))

        items.append(
            ExtractedItem(
                external_key=f"birac-cfp:{cid}",
                title=title[:240],
                original_url=detail_url,
                application_url=detail_url,
                raw_text=f"BIRAC {current_section} | {title} | URL: {detail_url}",
                fields=fields,
                claims=claims,
                subcategory="startup_funding",
            )
        )
        if len(items) >= max_items:
            break

    ctx.step("birac.grants_parsed", count=len(items))
    return items


class FundingScout(BaseAgent):
    agent_id = "funding_scout"
    name = "Funding Scout"
    description = "Discovers business finance, credit-linked schemes, scholarships, and government subsidy programmes."
    config = AgentConfig(
        category="funding",
        mandatory_fields=["title", "original_url"],
        subcategories=[
            "government_subsidy",
            "entrepreneurship_grant",
            "credit_linked_scheme",
            "msme_support",
            "startup_funding",
            "scholarship",
        ]
    )
    parsers = {
        "nbcfdc_schemes": nbcfdc_schemes,
        "sidbi_schemes": sidbi_schemes,
        "nsp_scholarships": nsp_scholarships,
        "birac_grants": birac_grants,
    }
