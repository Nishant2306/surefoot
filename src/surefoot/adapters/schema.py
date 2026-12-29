"""Rewrites a Pydantic JSON Schema into the plain form model providers accept."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


def provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Inline every `$ref` and require every property.

    Providers support references unevenly. Requiring optional fields makes the model
    write "no citations" on purpose instead of leaving them out by accident.
    """
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def rewrite(node: Any) -> Any:
        if isinstance(node, list):
            return [rewrite(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return rewrite(definitions[node["$ref"].rsplit("/", 1)[-1]])
        # Inside "properties" the keys are field names, so only real keywords are dropped.
        out = {
            key: {name: rewrite(sub) for name, sub in value.items()}
            if key == "properties"
            else rewrite(value)
            for key, value in node.items()
            if key not in ("default", "title")
        }
        if "properties" in out:
            out["required"] = list(out["properties"])
        return out

    result: dict[str, Any] = rewrite(schema)
    return result
