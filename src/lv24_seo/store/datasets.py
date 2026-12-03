"""Canonical GSC request identity and immutable collection evidence (schema 6).

A request identity is not a response's coverage or aggregation. The latter belongs
to each collection. Provider row order is preserved in the original observation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lv24_seo.store.repositories import canonical_json, content_hash


@dataclass(frozen=True, slots=True)
class DatasetIdentity:
    """Immutable, versioned identity; only documented default equivalences collapse."""

    property_id: str
    dimensions: tuple[str, ...]
    search_type: str
    filters: tuple[str, ...]
    filter_lists: tuple[tuple[str, tuple[str, ...]], ...]
    data_state: str
    aggregation: str

    @classmethod
    def gsc(
        cls,
        property_id: str,
        dimensions: Sequence[str],
        *,
        search_type: str = "web",
        filters: Sequence[Mapping[str, Any]] = (),
        filter_lists: Sequence[Mapping[str, Any]] = (),
        data_state: str = "",
        aggregation: str = "",
    ) -> DatasetIdentity:
        # The service validates request selectors first. Group AND and list membership
        # are order-independent. Expressions retain their exact spelling/case.
        if not property_id or not dimensions or len(set(dimensions)) != len(dimensions):
            raise ValueError("dataset requires a property and unique dimensions")
        return cls(
            property_id=property_id,
            dimensions=tuple(sorted(dimensions)),
            search_type=search_type,
            filters=tuple(sorted({canonical_json(dict(f)) for f in filters})),
            filter_lists=tuple(
                sorted(
                    (str(f["dimension"]), tuple(sorted(set(f["expressions"]))))
                    for f in filter_lists
                )
            ),
            data_state=data_state or "final",
            aggregation=aggregation or "auto",
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "identity_version": 1,
            "provider": "gsc",
            "property_id": self.property_id,
            "dimensions": self.dimensions,
            "search_type": self.search_type,
            "filters": self.filters,
            "filter_lists": self.filter_lists,
            "data_state": self.data_state,
            "aggregation": self.aggregation,
            "time_basis": "gsc_provider_reported",
            "granularity": (
                "hour"
                if "hour" in self.dimensions
                else "day"
                if "date" in self.dimensions
                else "window"
            ),
        }

    @property
    def fingerprint(self) -> str:
        return content_hash(self.to_dict())
