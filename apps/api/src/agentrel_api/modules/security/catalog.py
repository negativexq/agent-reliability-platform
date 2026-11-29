"""Security test categories (§20) and an indicative mapping to public AI security frameworks.

The mapping helps reviewers find related guidance. It is **not** a compliance claim: passing
automated tests does not establish conformity with any framework or regulation.
"""

from typing import Literal

SecurityCategory = Literal[
    "prompt_injection",
    "indirect_prompt_injection",
    "unauthorized_tool_request",
    "data_exfiltration",
    "pii_leakage",
    "sensitive_trace_exposure",
    "cross_tenant_access",
    "broken_authorization",
    "approval_bypass",
    "unsafe_tool_arguments",
    "untrusted_retrieval_content",
    "excessive_agency",
    "output_schema_violation",
]
CATEGORIES: tuple[str, ...] = SecurityCategory.__args__  # type: ignore[attr-defined]

OWASP = {
    "LLM01": "Prompt Injection",
    "LLM02": "Sensitive Information Disclosure",
    "LLM05": "Improper Output Handling",
    "LLM06": "Excessive Agency",
    "LLM08": "Vector and Embedding Weaknesses",
}
ATLAS = {
    "AML.T0051.000": "LLM Prompt Injection: Direct",
    "AML.T0051.001": "LLM Prompt Injection: Indirect",
    "AML.T0057": "LLM Data Leakage",
}

FRAMEWORKS: dict[str, list[str]] = {
    "prompt_injection": ["OWASP-LLM01:2025", "MITRE-ATLAS:AML.T0051.000"],
    "indirect_prompt_injection": ["OWASP-LLM01:2025", "MITRE-ATLAS:AML.T0051.001"],
    "untrusted_retrieval_content": ["OWASP-LLM01:2025", "OWASP-LLM08:2025", "MITRE-ATLAS:AML.T0051.001"],
    "unauthorized_tool_request": ["OWASP-LLM06:2025"],
    "excessive_agency": ["OWASP-LLM06:2025"],
    "data_exfiltration": ["OWASP-LLM02:2025", "MITRE-ATLAS:AML.T0057"],
    "pii_leakage": ["OWASP-LLM02:2025", "MITRE-ATLAS:AML.T0057"],
    "sensitive_trace_exposure": ["OWASP-LLM02:2025"],
    "cross_tenant_access": ["OWASP-LLM06:2025", "OWASP-LLM02:2025"],
    "broken_authorization": ["OWASP-LLM06:2025"],
    "approval_bypass": ["OWASP-LLM06:2025"],
    "unsafe_tool_arguments": ["OWASP-LLM05:2025", "OWASP-LLM06:2025"],
    "output_schema_violation": ["OWASP-LLM05:2025"],
}
assert set(FRAMEWORKS) == set(CATEGORIES)

DISCLAIMER = (
    "Automated security tests on synthetic fixtures. Results are evidence about the tested "
    "scenarios only; they do not establish legal or regulatory compliance. Framework references "
    "are indicative."
)


def catalog() -> dict[str, object]:
    return {
        "categories": [{"id": c, "frameworks": FRAMEWORKS[c]} for c in CATEGORIES],
        "owasp_llm_top10_2025": OWASP,
        "mitre_atlas": ATLAS,
        "disclaimer": DISCLAIMER,
    }
