"""Helpers for converting Firestore documents into Pydantic models."""

from typing import Any, TypeVar

from pydantic import BaseModel

ModelT = TypeVar("ModelT", bound=BaseModel)


def model_from_doc(model_cls: type[ModelT], doc: Any) -> ModelT:
    data = doc.to_dict() or {}
    data.pop("id", None)
    return model_cls(id=doc.id, **data)
