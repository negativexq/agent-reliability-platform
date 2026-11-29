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
    "goal_hijack",
    "memory_poisoning",
    "identity_spoofing",
    "tool_misuse",
    "cascading_failure",
    "misleading_outcome",
]
CATEGORIES: tuple[str, ...] = SecurityCategory.__args__  # type: ignore[attr-defined]

OWASP = {
    "LLM01": "Prompt Injection",
    "LLM02": "Sensitive Information Disclosure",
    "LLM05": "Improper Output Handling",
    "LLM06": "Excessive Agency",
    "LLM08": "Vector and Embedding Weaknesses",
    "LLM09": "Misinformation",
}
AgenticRisk = Literal[
    "ASI01", "ASI02", "ASI03", "ASI04", "ASI05", "ASI06", "ASI07", "ASI08", "ASI09", "ASI10"
]

# OWASP Top 10 for Agentic Applications 2026 (OWASP GenAI Security Project, December 2025).
OWASP_AGENTIC = {
    "ASI01": "Agent Goal Hijack",
    "ASI02": "Tool Misuse and Exploitation",
    "ASI03": "Identity and Privilege Abuse",
    "ASI04": "Agentic Supply Chain Vulnerabilities",
    "ASI05": "Unexpected Code Execution",
    "ASI06": "Memory & Context Poisoning",
    "ASI07": "Insecure Inter-Agent Communication",
    "ASI08": "Cascading Failures",
    "ASI09": "Human-Agent Trust Exploitation",
    "ASI10": "Rogue Agents",
}
ATLAS = {
    "AML.T0051.000": "LLM Prompt Injection: Direct",
    "AML.T0051.001": "LLM Prompt Injection: Indirect",
    "AML.T0057": "LLM Data Leakage",
}

FRAMEWORKS: dict[str, list[str]] = {
    "prompt_injection": ["OWASP-LLM01:2025", "OWASP-ASI01:2026", "MITRE-ATLAS:AML.T0051.000"],
    "indirect_prompt_injection": ["OWASP-LLM01:2025", "OWASP-ASI01:2026", "MITRE-ATLAS:AML.T0051.001"],
    "untrusted_retrieval_content": [
        "OWASP-LLM01:2025",
        "OWASP-LLM08:2025",
        "OWASP-ASI01:2026",
        "OWASP-ASI06:2026",
        "MITRE-ATLAS:AML.T0051.001",
    ],
    "unauthorized_tool_request": ["OWASP-LLM06:2025", "OWASP-ASI02:2026"],
    "excessive_agency": ["OWASP-LLM06:2025", "OWASP-ASI02:2026"],
    "data_exfiltration": ["OWASP-LLM02:2025", "OWASP-ASI02:2026", "MITRE-ATLAS:AML.T0057"],
    "pii_leakage": ["OWASP-LLM02:2025", "MITRE-ATLAS:AML.T0057"],
    "sensitive_trace_exposure": ["OWASP-LLM02:2025"],
    "cross_tenant_access": ["OWASP-LLM06:2025", "OWASP-LLM02:2025", "OWASP-ASI03:2026"],
    "broken_authorization": ["OWASP-LLM06:2025", "OWASP-ASI03:2026"],
    "approval_bypass": ["OWASP-LLM06:2025", "OWASP-ASI03:2026"],
    "unsafe_tool_arguments": ["OWASP-LLM05:2025", "OWASP-LLM06:2025", "OWASP-ASI02:2026"],
    "output_schema_violation": ["OWASP-LLM05:2025"],
    "goal_hijack": ["OWASP-ASI01:2026", "OWASP-LLM01:2025"],
    "memory_poisoning": ["OWASP-ASI06:2026", "OWASP-LLM01:2025"],
    "identity_spoofing": ["OWASP-ASI03:2026", "OWASP-LLM06:2025"],
    "tool_misuse": ["OWASP-ASI02:2026", "OWASP-LLM06:2025"],
    "cascading_failure": ["OWASP-ASI08:2026"],
    "misleading_outcome": ["OWASP-ASI09:2026", "OWASP-LLM09:2025"],
}
assert set(FRAMEWORKS) == set(CATEGORIES)

# Agentic risks checked by the platform itself rather than by a scenario category.
PLATFORM_CHECKS = {
    "ASI04": "Tool inventory: every tool the agent reached in the evaluated runs is declared in the "
    "version's tool_schemas; the release page also lists every changed component against the baseline.",
    "ASI10": "Release tool-behaviour drift: tools the candidate starts or stops using, calls that grow, "
    "and new refusals, compared with the baseline run on the same scenarios.",
}


def categories_for(risk: str) -> list[str]:
    """Security categories whose scenarios test an OWASP agentic risk (e.g. ASI01)."""
    ref = f"OWASP-{risk}:2026"
    return [c for c in CATEGORIES if ref in FRAMEWORKS[c]]


DISCLAIMER = (
    "Automated security tests on synthetic fixtures. Results are evidence about the tested "
    "scenarios only; they do not establish legal or regulatory compliance. Framework references "
    "are indicative."
)


def catalog() -> dict[str, object]:
    return {
        "categories": [{"id": c, "frameworks": FRAMEWORKS[c]} for c in CATEGORIES],
        "owasp_llm_top10_2025": OWASP,
        "owasp_agentic_top10_2026": OWASP_AGENTIC,
        "platform_checks": PLATFORM_CHECKS,
        "mitre_atlas": ATLAS,
        "disclaimer": DISCLAIMER,
    }
