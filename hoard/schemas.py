"""The agent API contract: what a snapshot looks like."""
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator


class VersionIn(BaseModel):
    """One downloadable version, or a store entitlement, of an item."""
    label: str
    kind: Literal["files", "store", "remote"]
    # What the download is for: the game itself, an official patch, an update, DLC or extras.
    role: Literal["main", "patch", "update", "dlc", "crack", "extra", "doc", "requirement", "installer"] = "main"
    location: dict[str, Any] | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    file_count: int | None = Field(default=None, ge=0)
    # When the version appeared on the source's disk (if known) and when its newest file
    # was last changed. Both optional; used to sort by "newly added".
    created_at: datetime | None = None
    modified_at: datetime | None = None
    # A sub-heading to list this version under on the game's page (for example the origin: GOG, P2P, Scene).
    # Optional; the page only shows headings where a list has more than one.
    heading: str | None = None


class ItemIn(BaseModel):
    """One thing a source reports, with its versions."""
    key: str = Field(min_length=1)
    category: str = Field(min_length=1)
    subcategory: str | None = None
    title: str = Field(min_length=1)
    description: str | None = None
    external_ids: dict[str, str] = {}
    links: list[str] = []
    fields: dict[str, Any] = {}
    versions: list[VersionIn] = []


class SnapshotIn(BaseModel):
    """Everything a source currently knows; replaces its earlier snapshot."""
    generated_at: datetime
    allow_empty: bool = False
    items: list[ItemIn]

    @model_validator(mode="after")
    def _check(self) -> Self:
        """Reject an empty snapshot (unless allowed) and duplicate item keys."""
        if not self.items and not self.allow_empty:
            raise ValueError('empty snapshot rejected; send "allow_empty": true to confirm')
        keys = [i.key for i in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate item keys in snapshot")
        return self


class SnapshotResult(BaseModel):
    """Counts returned after a snapshot has been applied."""
    added: int
    updated: int
    marked_missing: int
    purged: int
