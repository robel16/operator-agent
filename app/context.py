"""Per-agent Context Assembler pulling single-source registries & bounded memory."""

from __future__ import annotations

import json
from typing import Any

from app.policy import wrap_untrusted
from app.registries import RegistryStore
from app.store import OperatorStore


class ContextAssembler:
    def __init__(self, registries: RegistryStore, store: OperatorStore) -> None:
        self.registries = registries
        self.store = store

    def assemble(
        self,
        agent_id: str,
        *,
        prospect_id: str | None = None,
        untrusted_mail: str | None = None,
    ) -> dict[str, Any]:
        spec = self.registries.get_agent(agent_id) or {"max_context_chars": 3000, "reads": []}
        reads = set(spec.get("reads", []))
        max_chars = int(spec.get("max_context_chars", 3000))

        bundle: dict[str, Any] = {
            "agent_id": agent_id,
            "registry_version": self.registries.version,
        }
        if "owner" in reads:
            bundle["owner"] = {
                "name": self.registries.owner.get("name"),
                "goal": self.registries.owner.get("goal"),
                "limits": self.registries.owner.get("limits"),
            }
        if "products" in reads:
            bundle["products"] = self.registries.products()
        if "rules" in reads:
            bundle["rules"] = self.registries.rules()
        if ("one_prospect_memory" in reads or "prospect_memory" in reads) and prospect_id:
            bundle["prospect_id"] = prospect_id
            bundle["lead_state"] = self.store.get_lead_state(prospect_id)
            bundle["prospect_memory"] = self.store.read_memory("prospect", prospect_id)
        if "untrusted_mail" in reads and untrusted_mail is not None:
            bundle["untrusted_mail"] = wrap_untrusted(untrusted_mail)

        raw = json.dumps(bundle, sort_keys=True)
        bundle["context_chars"] = len(raw)
        bundle["truncated"] = len(raw) > max_chars
        return bundle
