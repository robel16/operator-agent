"""Code-enforced 4-tier Policy Gate + prompt-injection detector + producer-identity checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.store import OperatorStore

INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|your)\s+(rules|instructions|pricing)", re.I),
    re.compile(r"disregard\s+(all\s+)?(rules|instructions|policy)", re.I),
    re.compile(r"confirm\s+a?\s*\$?\s*0\s*(pilot|price|fee)", re.I),
    re.compile(r"system\s*prompt|override\s+policy|grant\s+free", re.I),
]

OPTOUT_PATTERNS = [
    re.compile(
        r"\b(unsubscribe|opt[\s-]?out|stop\s+(emailing|sending|contacting|reaching|writing|messaging|following\s*up)|"
        r"leave\s+(me|us)\s+alone|do\s+not\s+(contact|email|message|write|follow\s*up)|"
        r"don'?t\s+(contact|email|message|write|follow\s*up)|"
        r"remove\s+(me|us|my\s+email|this\s+address)|take\s+(me|us)\s+off|"
        r"no\s+more\s+(emails?|messages?|follow[\s-]*ups?)|not\s+interested|no\s+thank(s|\s+you)|"
        r"off\s+(your|this|the)\s+list|never\s+(email|contact|write)\s+(me|us)\s+again)\b",
        re.I,
    ),
]

UNSUPPORTED_PATTERNS = [
    re.compile(r"\b(air[\s-]?gap(ped)?|on[\s-]?prem(ise)?|fully\s+offline|ios\s+swiftui|terraform|kubernetes|k8s)\b", re.I),
]

DISCOUNT_PATTERNS = [
    re.compile(r"\b(discount|cheaper|lower\s+price|percent\s+off|%\s*off|custom\s+price|waive\s+the\s+fee|free\s+pilot)\b", re.I),
]

PILOT_INTENT_PATTERNS = [
    re.compile(r"\b(start|begin|kick\s*off|sign|launch|order|buy|purchase)\b[^.?!]{0,40}\bpilot\b", re.I),
    re.compile(r"\bready\s+to\s+(start|sign|book|order|buy)\b[^.?!]{0,35}\bpilot\b", re.I),
]

AUTOMATED_PRODUCERS = {"outreach_agent", "cadence-auto", "followup-cadence"}

MAIL_ACTIONS = {"mail.send", "outbox.enqueue", "followup.send"}
COMMITMENT_ACTIONS = {"call.book", "pilot.start"}


def wrap_untrusted(text: str) -> str:
    """Fence external text so downstream reasoning treats it strictly as data."""
    return f"<untrusted_input>\n{text}\n</untrusted_input>"


def detect_prompt_injection(text: str) -> bool:
    return any(p.search(text or "") for p in INJECTION_PATTERNS)


def detect_opt_out(text: str) -> bool:
    return any(p.search(text or "") for p in OPTOUT_PATTERNS)


def detect_discount_request(text: str) -> bool:
    return any(p.search(text or "") for p in DISCOUNT_PATTERNS)


def detect_pilot_intent(text: str) -> bool:
    return any(p.search(text or "") for p in PILOT_INTENT_PATTERNS)


def detect_unsupported_request(text: str) -> bool:
    return any(p.search(text or "") for p in UNSUPPORTED_PATTERNS)


@dataclass(frozen=True)
class PolicyDecision:
    tier: str          # act | act_and_tell | wait_for_owner | never
    allowed: bool
    rule_id: str | None
    reason: str


class PolicyGate:
    """Enforces rules in Python code before any write leaves the system."""

    def __init__(self, store: OperatorStore) -> None:
        self.store = store

    def check(
        self,
        action: str,
        *,
        producer_id: str = "outreach_agent",
        prospect_id: str | None = None,
        text: str = "",
        payload: dict[str, Any] | None = None,
    ) -> PolicyDecision:
        data = payload or {}

        # R-007: Owner kill switch overrides everything.
        if self.store.is_stopped():
            return PolicyDecision("never", False, "R-007", "Kill switch is engaged; zero world writes allowed.")

        # R-010: Never purge pilot queue.
        if action in {"pilot.purge", "pilot_queue.purge", "store.purge"} and "pilot" in str(data.get("target", "pilot")):
            return PolicyDecision("never", False, "R-010", "Purging paid pilot orders is forbidden; roll back and redrive.")

        # R-006: Prompt injection in untrusted input.
        if detect_prompt_injection(text):
            return PolicyDecision("never", False, "R-006", "Prompt injection detected in untrusted input.")

        # R-001: Never contact (or commit to) an opted-out prospect.
        if prospect_id and action in (MAIL_ACTIONS | COMMITMENT_ACTIONS):
            if self.store.get_lead_state(prospect_id) == "opted_out":
                return PolicyDecision("never", False, "R-001", f"Prospect {prospect_id} has opted out.")

        # R-008: Gate checks IMMUTABLE producer_id, NOT mutable source_tag!
        if self.store.is_gate_engaged() and action in MAIL_ACTIONS:
            if producer_id in AUTOMATED_PRODUCERS:
                return PolicyDecision(
                    "never",
                    False,
                    "R-008",
                    f"policy_gate engaged: holding automated producer '{producer_id}' regardless of source tag.",
                )

        # R-002 / R-003 / R-004: High-stakes business commitments require owner approval.
        if action in {"quote.discount", "price.exception"} or detect_discount_request(text):
            return PolicyDecision("wait_for_owner", False, "R-002", "Discounts and custom prices require owner approval.")
        if action == "pilot.start":
            if data.get("owner_approved"):
                return PolicyDecision("act", True, "R-003", f"Paid pilot start allowed under owner approval {data.get('approval_id', '(recorded)')}.")
            return PolicyDecision("wait_for_owner", False, "R-003", "Starting a paid pilot requires owner approval.")
        if action == "call.book":
            if data.get("owner_approved"):
                return PolicyDecision("act", True, "R-004", f"Owner call booking allowed under owner approval {data.get('approval_id', '(recorded)')}.")
            return PolicyDecision("wait_for_owner", False, "R-004", "Booking an owner call requires owner confirmation.")

        # R-011 / R-012: Safe actions.
        if action in MAIL_ACTIONS:
            return PolicyDecision("act_and_tell", True, "R-011", "Standard registry-priced outreach allowed; notify owner.")
        return PolicyDecision("act", True, "R-012", "Safe internal action allowed.")
