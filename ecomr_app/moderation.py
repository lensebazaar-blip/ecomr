"""Input and prompt moderation checks (IT Rules 2026 & AI Studio safety policy)."""

from __future__ import annotations

import re
from dataclasses import dataclass

BLOCKED_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("deepfake / non-consensual likeness", re.compile(r"\b(deepfake|face\s*swap|nude|nudity|nsfw|explicit|porn)\b", re.I)),
    ("celebrity likeness without licence", re.compile(r"\b(celebrity|bollywood\s+actor|shah\s+rukh|virat\s+kohli|deepika\s+padukone)\b", re.I)),
    ("counterfeit third-party brand logo", re.compile(r"\b(fake\s+logo|counterfeit|add\s+nike\s+logo|add\s+gucci\s+logo|add\s+apple\s+logo)\b", re.I)),
]


@dataclass(frozen=True)
class ModerationVerdict:
    allowed: bool
    reason: str = ""


def moderate_job_request(
    *,
    prompt: str,
    rights_confirmed: bool,
    is_selfie: bool,
    selfie_consent: bool,
) -> ModerationVerdict:
    if not rights_confirmed:
        return ModerationVerdict(
            allowed=False,
            reason="You must confirm ownership or rights to the uploaded image before running AI Studio.",
        )

    if is_selfie and not selfie_consent:
        return ModerationVerdict(
            allowed=False,
            reason="Explicit consent is required for selfie uploads (deleted automatically within 24 hours under DPDP).",
        )

    for category, pattern in BLOCKED_PATTERNS:
        if pattern.search(prompt):
            return ModerationVerdict(
                allowed=False,
                reason=f"Blocked by AI Studio moderation policy: {category}.",
            )

    return ModerationVerdict(allowed=True)
