from __future__ import annotations

import re

# Policy-style IDs such as POL-SEC-014 or HR-LEAVE-A1-0007.
_POLICY_ID_RE = re.compile(r"\b[A-Z]{2,6}(?:-[A-Z0-9]{2,6}){1,3}-\d{2,4}\b")
_ACRONYMS = ("GDPR", "HIPAA", "SOX", "PCI", "PII", "SOC2", "ISO27001", "CCPA")
_ACRONYM_RE = re.compile(r"\b(?:" + "|".join(_ACRONYMS) + r")\b")


def normalize_id(identifier: str) -> str:
    """`POL-SEC-014` -> `POLSEC014` (hyphen-free token for FTS)."""
    return re.sub(r"[^A-Za-z0-9]", "", identifier).upper()


def extract_ids(text: str) -> list[str]:
    """Distinct policy IDs and common acronyms in order of first appearance."""
    found: dict[str, None] = {}
    for match in sorted(
        [*_POLICY_ID_RE.finditer(text), *_ACRONYM_RE.finditer(text)], key=lambda m: m.start()
    ):
        found.setdefault(match.group(0), None)
    return list(found)
