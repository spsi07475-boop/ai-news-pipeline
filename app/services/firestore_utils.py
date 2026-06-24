"""Helpers for converting Firestore documents into Pydantic models."""

import json
from typing import Any, TypeVar

from pydantic import BaseModel

ModelT = TypeVar("ModelT", bound=BaseModel)


def model_from_doc(model_cls: type[ModelT], doc: Any) -> ModelT:
    data = doc.to_dict() or {}
    data.pop("id", None)
    if "source_id" in data and data["source_id"] is not None:
        data["source_id"] = str(data["source_id"])
    if "tags" in data and isinstance(data["tags"], str):
        try:
            parsed_tags = json.loads(data["tags"])
        except json.JSONDecodeError:
            parsed_tags = [tag.strip() for tag in data["tags"].split(",")]
        data["tags"] = (
            [str(tag).strip() for tag in parsed_tags if str(tag).strip()]
            if isinstance(parsed_tags, list)
            else []
        )
    return model_cls(id=doc.id, **data)
