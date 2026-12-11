"""Deterministic informational 'Check My Eligibility' evaluator for BECCI Schemes Directory.

Never guarantees eligibility and never fabricates government criteria.
Outputs one of:
- likely_eligible
- potentially_eligible
- not_eligible
- insufficient_information
along with exact per-criterion explanations and an official disclaimer.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from app.schemes_dir.models import GovScheme

DISCLAIMER = (
    "BECCI's eligibility check is strictly informational and based on published scheme guidelines. "
    "The issuing Government Department / Implementing Agency makes the sole and final decision on eligibility."
)


def evaluate_scheme_eligibility(scheme: GovScheme, profile: dict[str, Any]) -> dict[str, Any]:
    """Evaluates user-supplied profile attributes against a scheme's documented eligibility rules."""
    reasons: list[dict[str, str]] = []
    disqualified = False
    unknown_checks = 0
    matched_checks = 0

    # 1. Application window / expiry check
    today = dt.date.today()
    if scheme.verification_status == "expired" or (scheme.application_deadline and scheme.application_deadline < today):
        reasons.append({
            "criterion": "Application Status",
            "status": "not_met",
            "explanation": f"Application deadline ({scheme.application_deadline}) has passed. This scheme is currently closed/expired.",
        })
        disqualified = True
    elif scheme.application_status == "closed":
        reasons.append({
            "criterion": "Application Status",
            "status": "not_met",
            "explanation": "Applications for this scheme are currently marked closed by the issuing department.",
        })
        disqualified = True
    else:
        reasons.append({
            "criterion": "Application Status",
            "status": "met",
            "explanation": f"Scheme status is '{scheme.application_status}'." + (
                f" Deadline: {scheme.application_deadline.isoformat()}." if scheme.application_deadline else ""
            ),
        })
        matched_checks += 1

    # 2. Geography / State eligibility
    state_codes = [g.state_code for g in (scheme.geo_links or [])]
    user_state = (profile.get("state_code") or "").strip().upper()
    if "IN-ALL" in state_codes or scheme.geo_level == "national" or not state_codes:
        reasons.append({
            "criterion": "Geographic Coverage",
            "status": "met",
            "explanation": "This is a Central / Pan-India scheme open to eligible applicants across India.",
        })
        matched_checks += 1
    else:
        allowed_names = [g.state.name for g in scheme.geo_links if g.state] or state_codes
        if not user_state:
            unknown_checks += 1
            reasons.append({
                "criterion": "State Domicile",
                "status": "insufficient",
                "explanation": f"Scheme requires domicile/presence in {', '.join(allowed_names)}. Please supply your state.",
            })
        elif user_state in state_codes:
            matched_checks += 1
            reasons.append({
                "criterion": "State Domicile",
                "status": "met",
                "explanation": f"Your selected state matches the scheme's state eligibility ({', '.join(allowed_names)}).",
            })
        else:
            disqualified = True
            reasons.append({
                "criterion": "State Domicile",
                "status": "not_met",
                "explanation": f"This scheme is restricted to {', '.join(allowed_names)}; your selected state ({user_state}) is outside its jurisdiction.",
            })

    # 3. Community / Category eligibility (BC/OBC/SC/ST/EBC/Minority/General)
    allowed_comm = [c.upper() for c in (scheme.community_eligibility or []) if c]
    user_comm = (profile.get("community") or "").strip().upper()
    if not allowed_comm or "ALL" in allowed_comm or "GENERAL" in allowed_comm:
        reasons.append({
            "criterion": "Community Category",
            "status": "met",
            "explanation": "Open to all eligible communities (no exclusive community restriction documented).",
        })
        matched_checks += 1
    else:
        if not user_comm:
            unknown_checks += 1
            reasons.append({
                "criterion": "Community Category",
                "status": "insufficient",
                "explanation": f"Scheme targets {', '.join(scheme.community_eligibility)}. Provide your community category to verify.",
            })
        else:
            # Handle BC-A..E matching BC/OBC carefully without conflating Central OBC vs State BC
            bc_match = (user_comm.startswith("BC") and any(c.startswith("BC") or c == "OBC" for c in allowed_comm))
            obc_match = (user_comm == "OBC" and any(c == "OBC" or c.startswith("BC") for c in allowed_comm))
            if user_comm in allowed_comm or bc_match or obc_match:
                matched_checks += 1
                note = ""
                if (user_comm.startswith("BC") and "OBC" in allowed_comm and not any(c.startswith("BC") for c in allowed_comm)):
                    note = " Note: Central OBC (NCL) certificate is distinct from State BC certificate — verify Central OBC list inclusion."
                reasons.append({
                    "criterion": "Community Category",
                    "status": "met",
                    "explanation": f"Your category ({user_comm}) aligns with documented categories ({', '.join(scheme.community_eligibility)}).{note}",
                })
            else:
                disqualified = True
                reasons.append({
                    "criterion": "Community Category",
                    "status": "not_met",
                    "explanation": f"Scheme is specifically notified for {', '.join(scheme.community_eligibility)}, which does not match '{user_comm}'.",
                })

    # 4. Gender eligibility
    req_gender = (scheme.gender_eligibility or "All").strip().lower()
    user_gender = (profile.get("gender") or "").strip().lower()
    if req_gender in ("all", "", "any"):
        matched_checks += 1
        reasons.append({
            "criterion": "Gender Eligibility",
            "status": "met",
            "explanation": "Open to applicants of all genders.",
        })
    elif not user_gender:
        unknown_checks += 1
        reasons.append({
            "criterion": "Gender Eligibility",
            "status": "insufficient",
            "explanation": f"Scheme is designated for '{scheme.gender_eligibility}'. Please select your gender.",
        })
    elif user_gender == req_gender:
        matched_checks += 1
        reasons.append({
            "criterion": "Gender Eligibility",
            "status": "met",
            "explanation": f"Matches gender requirement ({scheme.gender_eligibility}).",
        })
    else:
        disqualified = True
        reasons.append({
            "criterion": "Gender Eligibility",
            "status": "not_met",
            "explanation": f"Scheme is specifically for {scheme.gender_eligibility} applicants.",
        })

    # 5. Annual Family Income limit (if documented)
    user_income = profile.get("annual_income_inr")
    if scheme.income_limit_inr:
        if user_income is None or user_income == "":
            unknown_checks += 1
            reasons.append({
                "criterion": "Annual Income Ceiling",
                "status": "insufficient",
                "explanation": f"Scheme specifies an income limit ({scheme.income_eligibility or f'₹{scheme.income_limit_inr:,}'}). Provide annual income to check.",
            })
        elif int(user_income) <= scheme.income_limit_inr:
            matched_checks += 1
            reasons.append({
                "criterion": "Annual Income Ceiling",
                "status": "met",
                "explanation": f"Supplied annual income (₹{int(user_income):,}) is within the documented ceiling ({scheme.income_eligibility or f'₹{scheme.income_limit_inr:,}'}).",
            })
        else:
            disqualified = True
            reasons.append({
                "criterion": "Annual Income Ceiling",
                "status": "not_met",
                "explanation": f"Supplied annual income (₹{int(user_income):,}) exceeds the documented ceiling ({scheme.income_eligibility or f'₹{scheme.income_limit_inr:,}'}).",
            })

    # 6. Age bounds (if documented)
    user_age = profile.get("age")
    if scheme.age_min is not None or scheme.age_max is not None:
        if user_age is None or user_age == "":
            unknown_checks += 1
            reasons.append({
                "criterion": "Age Limit",
                "status": "insufficient",
                "explanation": f"Scheme specifies age criteria ({scheme.age_eligibility}). Provide age to verify.",
            })
        else:
            age_val = int(user_age)
            too_young = scheme.age_min is not None and age_val < scheme.age_min
            too_old = scheme.age_max is not None and age_val > scheme.age_max
            if too_young or too_old:
                disqualified = True
                reasons.append({
                    "criterion": "Age Limit",
                    "status": "not_met",
                    "explanation": f"Supplied age ({age_val}) is outside documented age requirement ({scheme.age_eligibility}).",
                })
            else:
                matched_checks += 1
                reasons.append({
                    "criterion": "Age Limit",
                    "status": "met",
                    "explanation": f"Supplied age ({age_val}) satisfies documented age criteria ({scheme.age_eligibility}).",
                })

    # 7. Beneficiary role / profile check
    req_roles = [b.lower() for b in (scheme.beneficiary_types or []) if b]
    user_role = (profile.get("beneficiary_role") or "").strip().lower()
    if req_roles and user_role:
        if any(user_role in r or r in user_role for r in req_roles):
            matched_checks += 1
            reasons.append({
                "criterion": "Beneficiary Profile",
                "status": "met",
                "explanation": f"Your profile ({user_role}) matches target beneficiaries ({', '.join(scheme.beneficiary_types)}).",
            })
        else:
            unknown_checks += 1
            reasons.append({
                "criterion": "Beneficiary Profile",
                "status": "potentially",
                "explanation": f"Scheme primarily targets {', '.join(scheme.beneficiary_types)}. Confirm exact institutional rules before applying.",
            })

    # Final determination
    if disqualified:
        result = "not_eligible"
        label = "Not eligible based on supplied information"
    elif unknown_checks >= 2 or (unknown_checks > 0 and matched_checks <= 2):
        result = "insufficient_information"
        label = "Insufficient information"
    elif unknown_checks > 0 or not scheme.eligibility_summary:
        result = "potentially_eligible"
        label = "Potentially eligible"
    else:
        result = "likely_eligible"
        label = "Likely eligible"

    return {
        "scheme_id": scheme.id,
        "scheme_name": scheme.name,
        "result": result,
        "label": label,
        "reasons": reasons,
        "official_guidelines_url": scheme.official_guidelines_url,
        "official_application_url": scheme.official_application_url,
        "disclaimer": DISCLAIMER,
    }
