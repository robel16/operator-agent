"""Single-source-of-truth registry loader with JSON Schema validation."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from jsonschema import validate

from app.config import REGISTRIES_DIR


class RegistryStore:
    def __init__(self, registries_dir: Path | None = None) -> None:
        self.dir = registries_dir or REGISTRIES_DIR
        self.schemas_dir = self.dir / "schemas"
        self.owner: dict[str, Any] = self._load("owner.json")
        self.products_doc: dict[str, Any] = self._load("products.json")
        self.rules_doc: dict[str, Any] = self._load("rules.json")
        self.agents_doc: dict[str, Any] = self._load("agents.json")
        self.version: int = 1
        self.validate_all()

    def _load(self, name: str) -> dict[str, Any]:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def validate_all(self) -> None:
        """Validate every registry file against its JSON Schema if present."""
        if not self.schemas_dir.exists():
            return
        pairs = [
            (self.owner, "owner.schema.json"),
            (self.products_doc, "products.schema.json"),
            (self.rules_doc, "rules.schema.json"),
            (self.agents_doc, "agents.schema.json"),
        ]
        for doc, schema_name in pairs:
            schema_path = self.schemas_dir / schema_name
            if schema_path.exists():
                schema = json.loads(schema_path.read_text(encoding="utf-8"))
                validate(instance=doc, schema=schema)

    def products(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.products_doc.get("products", []))

    def get_product(self, product_id: str) -> dict[str, Any] | None:
        for p in self.products_doc.get("products", []):
            if p.get("id") == product_id:
                return copy.deepcopy(p)
        return None

    def rules(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.rules_doc.get("rules", []))

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        for a in self.agents_doc.get("agents", []):
            if a.get("id") == agent_id:
                return copy.deepcopy(a)
        return None

    def apply_owner_change(self, payload: dict[str, Any]) -> list[str]:
        """Apply a live owner.changed update (price, pilot price, rule, or product) to registries."""
        changes: list[str] = []
        product_id = payload.get("product_id") or "delivery-harness"
        for p in self.products_doc.get("products", []):
            if p.get("id") == product_id:
                if "price_per_change" in payload:
                    p["price_per_change"] = payload["price_per_change"]
                    changes.append(f"{product_id}.price_per_change={payload['price_per_change']}")
                if "pilot_price" in payload:
                    p["pilot_price"] = payload["pilot_price"]
                    changes.append(f"{product_id}.pilot_price={payload['pilot_price']}")

        if isinstance(payload.get("rule"), dict):
            new_rule = dict(payload["rule"])
            rule_id = new_rule.get("id", f"R-{len(self.rules_doc.get('rules', [])) + 1:03d}")
            new_rule["id"] = rule_id
            replaced = False
            for idx, r in enumerate(self.rules_doc.get("rules", [])):
                if r.get("id") == rule_id:
                    self.rules_doc["rules"][idx] = new_rule
                    replaced = True
                    break
            if not replaced:
                self.rules_doc.setdefault("rules", []).append(new_rule)
            changes.append(f"rule:{rule_id}")

        if isinstance(payload.get("products"), list):
            self.products_doc["products"] = copy.deepcopy(payload["products"])
            changes.append(f"products_replaced:{len(payload['products'])}")

        if changes:
            self.validate_all()
            self.version += 1
        return changes
