"""Per-agent Context Assembler pulling single-source registries & bounded memory."""

from __future__ import annotations

import json
from typing import Any

from app.policy import wrap_untrusted
from app.registries import RegistryStore
from app.store import OperatorStore


def _trim_memory_rows(rows: list[dict[str, Any]], max_items: int = 8, max_val_chars: int = 160) -> list[dict[str, Any]]:
    trimmed: list[dict[str, Any]] = []
    for row in rows[:max_items]:
        entry = dict(row)
        val = entry.get("value")
        raw = json.dumps(val, sort_keys=True) if not isinstance(val, str) else val
        if len(raw) > max_val_chars:
            entry["value"] = raw[:max_val_chars] + "..."
        trimmed.append(entry)
    return trimmed


class ContextAssembler:
    def __init__(self, registries: RegistryStore, store: OperatorStore) -> None:
        self.registries = registries
        self.store = store

    def _populate_slices(
        self,
        bundle: dict[str, Any],
        reads: set[str],
        *,
        prospect_id: str | None = None,
        untrusted_mail: str | None = None,
    ) -> None:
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
        if "one_prospect_memory" in reads and prospect_id:
            bundle["prospect_id"] = prospect_id
            bundle["lead_state"] = self.store.get_lead_state(prospect_id)
            bundle["prospect_memory"] = self.store.read_memory("prospect", prospect_id)
        if "prospect_memory" in reads:
            if prospect_id:
                bundle["prospect_id"] = prospect_id
                bundle["lead_state"] = self.store.get_lead_state(prospect_id)
                bundle["prospect_memory"] = self.store.read_memory("prospect", prospect_id)
            else:
                bundle["prospect_memory"] = _trim_memory_rows(self.store.list_active_memory("prospect"), max_items=10, max_val_chars=120)
        if "work_memory" in reads:
            bundle["work_memory"] = _trim_memory_rows(self.store.list_active_memory("work"), max_items=20, max_val_chars=160)
        if "business_memory" in reads:
            bundle["business_memory"] = _trim_memory_rows(self.store.list_active_memory("business"), max_items=12, max_val_chars=160)
        if "pilot_orders" in reads:
            work_pilots = [
                row
                for row in self.store.list_active_memory("work")
                if str(row.get("entity_id", "")).startswith("pilot:")
            ]
            pilot_apps = [a for a in self.store.list_approvals() if a.get("kind") == "pilot_start"]
            bundle["pilot_orders"] = {
                "work": _trim_memory_rows(work_pilots, max_items=15, max_val_chars=160),
                "approvals": pilot_apps[:10],
            }
        if "untrusted_mail" in reads and untrusted_mail is not None:
            bundle["untrusted_mail"] = wrap_untrusted(untrusted_mail)

    @staticmethod
    def _enforce_budget(bundle: dict[str, Any], max_chars: int) -> None:
        # Include metadata keys upfront so final serialized length is strictly <= max_chars.
        bundle["truncated"] = False
        bundle["original_chars"] = 0
        bundle["context_chars"] = 0
        original_chars = len(json.dumps(bundle, sort_keys=True))
        bundle["original_chars"] = original_chars
        truncated = False

        # Step 1: Trim untrusted_mail inside the safety fence first.
        if len(json.dumps(bundle, sort_keys=True)) > max_chars and isinstance(bundle.get("untrusted_mail"), str):
            truncated = True
            inner = bundle["untrusted_mail"]
            inner = inner.replace("<untrusted_input>\n", "").replace("\n</untrusted_input>", "")
            excess = len(json.dumps(bundle, sort_keys=True)) - max_chars + 32
            keep = max(40, len(inner) - excess)
            bundle["untrusted_mail"] = wrap_untrusted(inner[:keep] + ("..." if keep < len(inner) else ""))

        # Step 2: Compact verbose rules/products text first so specialist work/pilot slices stay intact.
        if len(json.dumps(bundle, sort_keys=True)) > max_chars and isinstance(bundle.get("rules"), list):
            truncated = True
            bundle["rules"] = [{"id": r.get("id"), "tier": r.get("tier")} for r in bundle["rules"] if isinstance(r, dict)]

        # Step 3: Trim remaining variable memory lists / rules / products until serialized JSON fits max_chars.
        for key in ("business_memory", "rules", "products", "work_memory", "prospect_memory", "pilot_orders"):
            if len(json.dumps(bundle, sort_keys=True)) <= max_chars:
                break
            val = bundle.get(key)
            if isinstance(val, list):
                while len(json.dumps(bundle, sort_keys=True)) > max_chars and val:
                    truncated = True
                    val.pop()
            elif isinstance(val, dict):
                for subk in list(val.keys()):
                    if len(json.dumps(bundle, sort_keys=True)) <= max_chars:
                        break
                    subv = val[subk]
                    if isinstance(subv, list):
                        while len(json.dumps(bundle, sort_keys=True)) > max_chars and subv:
                            truncated = True
                            subv.pop()
                    elif isinstance(subv, str) and len(subv) > 80:
                        truncated = True
                        val[subk] = subv[:80] + "..."

        # Step 3: Last-resort cap on remaining variable slices while preserving core identity fields.
        if len(json.dumps(bundle, sort_keys=True)) > max_chars:
            for key in ("untrusted_mail", "prospect_memory", "work_memory", "business_memory", "pilot_orders"):
                if key in bundle and len(json.dumps(bundle, sort_keys=True)) > max_chars:
                    truncated = True
                    bundle[key] = "[truncated]"

        bundle["truncated"] = truncated
        # Compute digits width carefully so context_chars reflects exact serialized length <= max_chars.
        bundle["context_chars"] = len(json.dumps(bundle, sort_keys=True))
        bundle["context_chars"] = len(json.dumps(bundle, sort_keys=True))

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
            "max_context_chars": max_chars,
        }
        self._populate_slices(bundle, reads, prospect_id=prospect_id, untrusted_mail=untrusted_mail)
        self._enforce_budget(bundle, max_chars)
        return bundle

    def measure_monolith_context(
        self,
        *,
        prospect_id: str | None = None,
        untrusted_mail: str | None = None,
    ) -> int:
        """Measure unsplit monolith context size (all scopes merged) to benchmark the 5-agent split."""
        all_reads = {
            "owner",
            "products",
            "rules",
            "one_prospect_memory",
            "prospect_memory",
            "work_memory",
            "business_memory",
            "pilot_orders",
            "untrusted_mail",
        }
        bundle: dict[str, Any] = {
            "agent_id": "monolith",
            "registry_version": self.registries.version,
        }
        self._populate_slices(bundle, all_reads, prospect_id=prospect_id, untrusted_mail=untrusted_mail)
        return len(json.dumps(bundle, sort_keys=True))
