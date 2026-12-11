"""Seeders for the configurable A-J Category Master, India-wide States/UTs, Telangana/AP Districts, and Source Trust Registry."""
from __future__ import annotations

import re
from sqlalchemy.orm import Session

from app.schemes_dir.models import DirectorySource, GeoDistrict, GeoState, SchemeCategory


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# --------------------------------------------------------------------------- PART 2: Configurable Category Master (A-J)
CATEGORY_GROUPS: list[dict] = [
    {
        "id": "cat-women",
        "group_code": "A",
        "name": "Women & Women Entrepreneurship",
        "icon_name": "Sparkles",
        "sort_order": 10,
        "description": "Schemes supporting women entrepreneurs, women-owned MSMEs, SHGs, education, and livelihoods.",
        "subcategories": [
            "Women entrepreneurs", "Women-owned MSMEs", "Women startups", "Self-help groups",
            "Women livelihood programmes", "Women skill development", "Women education",
            "Women financial assistance", "Women agricultural programmes",
            "Women-led manufacturing", "Women-led cooperatives",
        ],
    },
    {
        "id": "cat-students",
        "group_code": "B",
        "name": "Students & Education",
        "icon_name": "GraduationCap",
        "sort_order": 20,
        "description": "School, college, PG, research fellowships, overseas scholarships, fee reimbursement, and skill training.",
        "subcategories": [
            "School scholarships", "College scholarships", "University scholarships",
            "Postgraduate scholarships", "Research fellowships", "Overseas education assistance",
            "Tuition fee reimbursement", "Hostel assistance", "Competitive examination assistance",
            "Technical education", "Vocational education", "Skill training",
            "SC/ST/OBC/EBC/minority scholarships", "Scholarships for students with disabilities",
            "Girl child education",
        ],
    },
    {
        "id": "cat-msme",
        "group_code": "C",
        "name": "MSME & Business",
        "icon_name": "Building2",
        "sort_order": 30,
        "description": "Capital/interest subsidies, credit guarantees, machinery upgrades, exports, IP, and cluster support.",
        "subcategories": [
            "MSME subsidies", "MSME credit support", "Credit guarantee schemes", "Interest subsidies",
            "Capital subsidies", "Technology upgrades", "Machinery assistance", "Manufacturing support",
            "Business expansion", "Business formalisation", "Quality certification",
            "Intellectual property assistance", "Marketing assistance", "Export support",
            "Government procurement support", "Cluster development", "Industrial infrastructure",
            "Entrepreneurship development", "Business rehabilitation",
        ],
    },
    {
        "id": "cat-community",
        "group_code": "D",
        "name": "SC/ST/OBC/EBC & Community Development",
        "icon_name": "Users",
        "sort_order": 40,
        "description": "Targeted entrepreneurship, concessional finance, education, and development corporation programmes.",
        "subcategories": [
            "SC entrepreneurship", "ST entrepreneurship", "OBC entrepreneurship",
            "EBC economic development", "Scheduled Caste development corporations",
            "Scheduled Tribe development corporations", "Backward Classes development corporations",
            "Minority development corporations", "Community livelihood programmes",
            "Education assistance", "Self-employment", "Subsidised loans",
            "Skill development", "Hostels and educational support",
        ],
    },
    {
        "id": "cat-startups",
        "group_code": "E",
        "name": "Startups & Innovation",
        "icon_name": "Rocket",
        "sort_order": 50,
        "description": "Seed funding, incubation, deep-tech grants, R&D commercialisation, and state startup missions.",
        "subcategories": [
            "Startup India", "State startup programmes", "Seed funding", "Incubation",
            "Research and development", "Innovation grants", "Technology commercialisation",
            "Deep-tech support", "Women-led startups", "Student startups", "Manufacturing startups",
        ],
    },
    {
        "id": "cat-agriculture",
        "group_code": "F",
        "name": "Farmers & Agriculture",
        "icon_name": "Sprout",
        "sort_order": 60,
        "description": "Crop insurance, agri-credit, farm machinery, horticulture, dairy, fisheries, FPOs, and food processing.",
        "subcategories": [
            "Crop insurance", "Farmer income support", "Agricultural credit", "Irrigation",
            "Farm machinery", "Seeds and fertilisers", "Horticulture", "Dairy", "Fisheries",
            "Poultry", "Animal husbandry", "Organic farming", "Food processing",
            "Farmer producer organisations", "Agricultural startups",
        ],
    },
    {
        "id": "cat-artisans",
        "group_code": "G",
        "name": "Artisans, Weavers & Traditional Occupations",
        "icon_name": "Hammer",
        "sort_order": 70,
        "description": "Handloom, handicrafts, toolkits, working capital, design, and marketing for traditional crafts.",
        "subcategories": [
            "Handloom", "Handicrafts", "Traditional crafts", "Toolkits", "Working capital",
            "Skill development", "Design development", "Marketing support",
            "Artisan entrepreneurship", "Weaver welfare", "Traditional occupation development",
        ],
    },
    {
        "id": "cat-youth",
        "group_code": "H",
        "name": "Youth & Employment",
        "icon_name": "Briefcase",
        "sort_order": 80,
        "description": "Employment generation, apprenticeships, self-employment, vocational training, and career support.",
        "subcategories": [
            "Employment programmes", "Apprenticeships", "Self-employment",
            "Youth entrepreneurship", "Skill development", "Vocational training",
            "Career development", "Unemployment assistance",
        ],
    },
    {
        "id": "cat-pwd",
        "group_code": "I",
        "name": "Persons with Disabilities",
        "icon_name": "HeartHandshake",
        "sort_order": 90,
        "description": "Scholarships, assistive devices, accessibility, self-employment, and rehabilitation schemes.",
        "subcategories": [
            "Education", "Scholarships", "Employment", "Self-employment",
            "Entrepreneurship", "Assistive devices", "Accessibility support", "Rehabilitation",
        ],
    },
    {
        "id": "cat-other",
        "group_code": "J",
        "name": "Other Essential Categories",
        "icon_name": "Globe",
        "sort_order": 100,
        "description": "Renewable energy, green businesses, healthcare, housing, transport, exports, cooperatives, and digital adoption.",
        "subcategories": [
            "Senior citizens", "Healthcare", "Housing", "Rural development", "Urban development",
            "Social security", "Pension", "Food security", "Transport", "Logistics", "Tourism",
            "Renewable energy", "Green businesses", "Exporters", "Traders", "Retail businesses",
            "Cooperatives", "Construction", "Infrastructure", "Industrial development",
            "Environment", "Digital adoption",
        ],
    },
]


# --------------------------------------------------------------------------- PART 10: India-wide States & UTs
INDIA_STATES: list[tuple[str, str, str, int]] = [
    ("IN-TG", "Telangana", "state", 1),
    ("IN-AP", "Andhra Pradesh", "state", 2),
    ("IN-ALL", "Central Government (All India)", "national", 3),
    ("IN-AN", "Andaman and Nicobar Islands", "union_territory", 40),
    ("IN-AR", "Arunachal Pradesh", "state", 20),
    ("IN-AS", "Assam", "state", 20),
    ("IN-BR", "Bihar", "state", 20),
    ("IN-CH", "Chandigarh", "union_territory", 40),
    ("IN-CT", "Chhattisgarh", "state", 20),
    ("IN-DN", "Dadra and Nagar Haveli and Daman and Diu", "union_territory", 40),
    ("IN-DL", "Delhi", "union_territory", 15),
    ("IN-GA", "Goa", "state", 20),
    ("IN-GJ", "Gujarat", "state", 12),
    ("IN-HR", "Haryana", "state", 20),
    ("IN-HP", "Himachal Pradesh", "state", 20),
    ("IN-JK", "Jammu and Kashmir", "union_territory", 30),
    ("IN-JH", "Jharkhand", "state", 20),
    ("IN-KA", "Karnataka", "state", 10),
    ("IN-KL", "Kerala", "state", 15),
    ("IN-LA", "Ladakh", "union_territory", 35),
    ("IN-LD", "Lakshadweep", "union_territory", 45),
    ("IN-MP", "Madhya Pradesh", "state", 18),
    ("IN-MH", "Maharashtra", "state", 10),
    ("IN-MN", "Manipur", "state", 25),
    ("IN-ML", "Meghalaya", "state", 25),
    ("IN-MZ", "Mizoram", "state", 25),
    ("IN-NL", "Nagaland", "state", 25),
    ("IN-OR", "Odisha", "state", 18),
    ("IN-PY", "Puducherry", "union_territory", 35),
    ("IN-PB", "Punjab", "state", 18),
    ("IN-RJ", "Rajasthan", "state", 18),
    ("IN-SK", "Sikkim", "state", 25),
    ("IN-TN", "Tamil Nadu", "state", 10),
    ("IN-TR", "Tripura", "state", 25),
    ("IN-UP", "Uttar Pradesh", "state", 15),
    ("IN-UT", "Uttarakhand", "state", 20),
    ("IN-WB", "West Bengal", "state", 15),
]

TELANGANA_DISTRICTS: list[str] = [
    "Adilabad", "Bhadradri Kothagudem", "Hanumakonda", "Hyderabad", "Jagtial", "Jangaon",
    "Jayashankar Bhupalpally", "Jogulamba Gadwal", "Kamareddy", "Karimnagar", "Khammam",
    "Komaram Bheem Asifabad", "Mahabubabad", "Mahabubnagar", "Mancherial", "Medak",
    "Medchal-Malkajgiri", "Mulugu", "Nagarkurnool", "Nalgonda", "Narayanpet", "Nirmal",
    "Nizamabad", "Peddapalli", "Rajanna Sircilla", "Rangareddy", "Sangareddy", "Siddipet",
    "Suryapet", "Vikarabad", "Wanaparthy", "Warangal", "Yadadri Bhuvanagiri",
]

ANDHRA_PRADESH_DISTRICTS: list[str] = [
    "Alluri Sitharama Raju", "Anakapalli", "Anantapuramu", "Annamayya", "Bapatla", "Chittoor",
    "Dr. B.R. Ambedkar Konaseema", "East Godavari", "Eluru", "Guntur", "Kakinada", "Krishna",
    "Kurnool", "Nandyal", "NTR (Vijayawada)", "Palnadu", "Parvathipuram Manyam", "Prakasam",
    "Sri Potti Sriramulu Nellore", "Sri Sathya Sai", "Srikakulam", "Tirupati", "Visakhapatnam",
    "Vizianagaram", "West Godavari", "YSR Kadapa",
]

# --------------------------------------------------------------------------- PART 3 & 9: Official Source Trust Registry
OFFICIAL_DIRECTORY_SOURCES: list[dict] = [
    # Priority 1: Telangana
    {
        "id": "src-tg-epass",
        "name": "Telangana ePASS & BC Welfare Department",
        "authority_name": "Backward Classes Welfare Department, Government of Telangana",
        "official_domain": "telanganaepass.cgg.gov.in",
        "base_url": "https://telanganaepass.cgg.gov.in/",
        "jurisdiction_level": "state",
        "state_code": "IN-TG",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Post-Matric Scholarships (RTF/MTF), Mahatma Jyotiba Phule Overseas Vidya Nidhi, and BC Welfare schemes.",
    },
    {
        "id": "src-tg-bc-corp",
        "name": "Telangana Backward Classes Cooperative Finance Corporation (TGBCCFC)",
        "authority_name": "Telangana Backward Classes Cooperative Finance Corporation",
        "official_domain": "tsobmms.cgg.gov.in",
        "base_url": "https://tsobmms.cgg.gov.in/",
        "jurisdiction_level": "state",
        "state_code": "IN-TG",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Telangana BC economic support, self-employment subsidies, and artisan grants.",
    },
    {
        "id": "src-tg-industries",
        "name": "Telangana Industries & Commerce Department (TS-iPASS / T-IDEA / T-PRIDE)",
        "authority_name": "Industries & Commerce Department, Government of Telangana",
        "official_domain": "ipass.telangana.gov.in",
        "base_url": "https://ipass.telangana.gov.in/",
        "jurisdiction_level": "state",
        "state_code": "IN-TG",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Industrial investment incentives, MSME subsidies, women & SC/ST/BC entrepreneur policies.",
    },
    # Priority 2: Andhra Pradesh
    {
        "id": "src-ap-jnanabhumi",
        "name": "Andhra Pradesh JnanaBhumi (BC Welfare & Higher Education)",
        "authority_name": "Backward Classes Welfare Department, Government of Andhra Pradesh",
        "official_domain": "jnanabhumi.apcfss.in",
        "base_url": "https://jnanabhumi.apcfss.in/",
        "jurisdiction_level": "state",
        "state_code": "IN-AP",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Post-Matric RTF/MTF Scholarships and NTR Videshi Vidyadharana Overseas Scholarship.",
    },
    {
        "id": "src-ap-obmms",
        "name": "AP OBMMS & Backward Classes Cooperative Finance Corporation",
        "authority_name": "AP Backward Classes Cooperative Finance Corporation, Govt of Andhra Pradesh",
        "official_domain": "apobmms.apcfss.in",
        "base_url": "https://apobmms.apcfss.in/",
        "jurisdiction_level": "state",
        "state_code": "IN-AP",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Bank-linked self-employment subsidies and microenterprise finance for BC/EBC communities.",
    },
    # Priority 3: Central Government & National Financial Institutions
    {
        "id": "src-nsp-india",
        "name": "National Scholarship Portal (NSP) — Government of India",
        "authority_name": "Ministry of Electronics & IT / Ministry of Social Justice & Empowerment",
        "official_domain": "scholarships.gov.in",
        "base_url": "https://scholarships.gov.in/All-Scholarships",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Official Academic Year 2026-27 Central Sector, PM YASASVI OBC/EBC/DNT, AICTE, UGC, and MNRE scholarships.",
    },
    {
        "id": "src-nbcfdc",
        "name": "National Backward Classes Finance & Development Corporation (NBCFDC)",
        "authority_name": "Ministry of Social Justice & Empowerment, Government of India",
        "official_domain": "nbcfdc.gov.in",
        "base_url": "https://nbcfdc.gov.in/nbcfdc/web/en",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 4,
        "source_type": "financial_institution",
        "notes": "Concessional term loans, microfinance, Mahila Samriddhi Yojana, and New Swarnima schemes for OBCs.",
    },
    {
        "id": "src-mosje",
        "name": "Ministry of Social Justice & Empowerment (MoSJE)",
        "authority_name": "Ministry of Social Justice & Empowerment, Government of India",
        "official_domain": "socialjustice.gov.in",
        "base_url": "https://socialjustice.gov.in/schemes/",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 1,
        "source_type": "ministry_publication",
        "notes": "PM-YASASVI, National Overseas Scholarship, SHRESHTA, and Venture Capital Fund for Backward Classes.",
    },
    {
        "id": "src-sidbi",
        "name": "Small Industries Development Bank of India (SIDBI)",
        "authority_name": "Small Industries Development Bank of India (SIDBI)",
        "official_domain": "www.sidbi.in",
        "base_url": "https://www.sidbi.in/",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 4,
        "source_type": "financial_institution",
        "notes": "PRAYAAS, Direct MSME Loans, Machinery Finance, Green Finance, and Innovation Challenge Funds.",
    },
    {
        "id": "src-birac",
        "name": "DBT-BIRAC National Biotechnology & DeepTech Startup Grants",
        "authority_name": "Biotechnology Industry Research Assistance Council (BIRAC), Dept. of Biotechnology",
        "official_domain": "birac.nic.in",
        "base_url": "https://birac.nic.in/cfp.php",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 2,
        "source_type": "official_notification",
        "notes": "BioNEST incubation, Bio-AI, National Green Hydrogen, Product Commercialization, and BIG startup grants.",
    },
    {
        "id": "src-myscheme",
        "name": "myScheme — National Government Schemes Platform",
        "authority_name": "National e-Governance Division (NeGD), MeitY, Government of India",
        "official_domain": "www.myscheme.gov.in",
        "base_url": "https://www.myscheme.gov.in/",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Central government discovery portal for citizen and business welfare schemes.",
    },
    {
        "id": "src-startupindia",
        "name": "Startup India — DPIIT, Ministry of Commerce & Industry",
        "authority_name": "Department for Promotion of Industry and Internal Trade (DPIIT)",
        "official_domain": "www.startupindia.gov.in",
        "base_url": "https://www.startupindia.gov.in/",
        "jurisdiction_level": "central",
        "state_code": "IN-ALL",
        "trust_tier": 1,
        "source_type": "official_portal",
        "notes": "Startup India Seed Fund Scheme (SISFS), Credit Guarantee Scheme for Startups (CGSS), and DPIIT recognition.",
    },
]


def seed_directory_taxonomy(session: Session) -> dict[str, int]:
    """Idempotently seeds Categories A-J, All Indian States/UTs, Telangana/AP Districts, and Official Sources."""
    cats_created = 0
    for grp in CATEGORY_GROUPS:
        parent = session.get(SchemeCategory, grp["id"])
        if not parent:
            parent = SchemeCategory(
                id=grp["id"],
                slug=_slug(grp["name"]),
                name=grp["name"],
                group_code=grp["group_code"],
                parent_id=None,
                description=grp["description"],
                icon_name=grp["icon_name"],
                sort_order=grp["sort_order"],
                active=True,
            )
            session.add(parent)
            cats_created += 1

        for idx, sub_name in enumerate(grp["subcategories"], start=1):
            sub_id = f"{grp['id']}-{_slug(sub_name)}"[:64]
            if not session.get(SchemeCategory, sub_id):
                sub_slug = f"{grp['group_code'].lower()}-{_slug(sub_name)}"[:96]
                session.add(
                    SchemeCategory(
                        id=sub_id,
                        slug=sub_slug,
                        name=sub_name,
                        group_code=grp["group_code"],
                        parent_id=grp["id"],
                        description=f"{sub_name} under {grp['name']}",
                        icon_name=grp["icon_name"],
                        sort_order=grp["sort_order"] * 10 + idx,
                        active=True,
                    )
                )
                cats_created += 1

    states_created = 0
    for code, name, kind, rank in INDIA_STATES:
        if not session.get(GeoState, code):
            session.add(GeoState(code=code, name=name, kind=kind, priority_rank=rank, active=True))
            states_created += 1

    session.flush()

    districts_created = 0
    for state_code, names in (("IN-TG", TELANGANA_DISTRICTS), ("IN-AP", ANDHRA_PRADESH_DISTRICTS)):
        for d_name in names:
            d_id = f"{state_code.lower()}-{_slug(d_name)}"[:64]
            if not session.get(GeoDistrict, d_id):
                session.add(GeoDistrict(id=d_id, state_code=state_code, name=d_name, active=True))
                districts_created += 1

    sources_created = 0
    for src in OFFICIAL_DIRECTORY_SOURCES:
        if not session.get(DirectorySource, src["id"]):
            session.add(DirectorySource(**src))
            sources_created += 1

    session.commit()
    return {
        "categories_created": cats_created,
        "states_created": states_created,
        "districts_created": districts_created,
        "sources_created": sources_created,
    }
