"""Read stored ``chat_messages.citations`` into the shared :class:`Citation` shape.

Used only when reading (Task 7.8). Nothing is rewritten in the database.

Two stored shapes are known:

* **Current** (what the ``citations`` SSE event sends and the orchestrator
  stores): ``index``, ``chunk_id``, ``source_file``, ``section``,
  ``page_numbers``, ``snippet``, ``score``, ``language``. Unknown extra keys
  are ignored (see :class:`Citation`).
* **Legacy** (written by the demo seed and shown in older docs):
  ``document``, ``article``, ``page``, ``chunk_id``. Mapped as
  ``document`` -> ``source_file``, ``article`` -> ``section``,
  ``page`` -> ``page_numbers=[page]``, ``chunk_id`` -> ``chunk_id``; ``index``
  is the stored ``index`` if present, else the 1-based position in the list.
  ``snippet``, ``score`` and ``language`` were never stored, so they are
  ``None``. Nothing is invented.

A row is converted as a whole: if any item cannot be read, or the value is
not a list, the row's citations are ``[]``. The caller never sees a partial
or guessed list.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.schemas.chat import Citation

logger = logging.getLogger("smartcampus.chat.citations")


class _Unreadable(Exception):
    """One stored citation item cannot be converted."""


def _legacy_pages(value: Any) -> Optional[List[int]]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise _Unreadable("page is a boolean")
    if isinstance(value, int):
        return [value]
    if isinstance(value, list) and all(
        isinstance(p, int) and not isinstance(p, bool) for p in value
    ):
        return list(value)
    raise _Unreadable("page is not an integer or a list of integers")


def _convert_item(item: Any, position: int) -> Citation:
    if not isinstance(item, dict):
        raise _Unreadable("citation item is not an object")
    if "source_file" in item:
        return Citation.model_validate(item)
    if "document" in item:
        legacy: Dict[str, Any] = {
            "index": item.get("index", position),
            "chunk_id": item.get("chunk_id"),
            "source_file": item.get("document"),
            "section": item.get("article"),
            "page_numbers": _legacy_pages(item.get("page")),
            "snippet": None,
            "score": None,
            "language": None,
        }
        return Citation.model_validate(legacy)
    raise _Unreadable("unknown citation shape")


def citations_from_stored(raw: Any) -> List[Citation]:
    """Convert a stored ``citations`` value; ``[]`` when it cannot be read."""
    if raw is None:
        return []
    value = raw
    if isinstance(raw, (str, bytes)):
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            logger.debug("stored citations unreadable: reason=invalid_json")
            return []
    if not isinstance(value, list):
        logger.debug("stored citations unreadable: reason=not_a_list")
        return []
    try:
        return [_convert_item(item, pos) for pos, item in enumerate(value, start=1)]
    except (_Unreadable, ValidationError, TypeError) as exc:
        # Only the failure kind is logged, never the stored values.
        logger.debug(
            "stored citations unreadable: reason=%s items=%d",
            type(exc).__name__,
            len(value),
        )
        return []
