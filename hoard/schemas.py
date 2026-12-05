"""The agent API contract: what a snapshot looks like."""
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

# A release's role: the section of the item's page. "main" is the thing itself (the game, the movie, a season).
ROLES = ("main", "dlc", "update", "extra")


class ReleaseIn(BaseModel):
    """One downloadable thing of an item (a release folder, an installer set, an update), or a store entitlement.

    An agent that knows what a release is sends its role (and for an extra its tag); otherwise the server decides
    both from the folder and the name. `folder` is the @ folder the release sits in, without the @ (folder agent).
    """
    label: str
    delivery: Literal["files", "store", "remote"]
    role: Literal["main", "dlc", "update", "extra"] | None = None
    # What kind of extra: patch, crack, doc, trainer... Free text, shown as a label; only for role "extra".
    tag: str | None = None
    # Where the files came from (GOG, Scene, P2P); the server takes it from an @ folder of the game itself.
    origin: str | None = None
    folder: str | None = None
    location: dict[str, Any] | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    file_count: int | None = Field(default=None, ge=0)
    # When the release appeared on the source's disk (if known) and when its newest file
    # was last changed. Both optional; used to sort by "newly added".
    created_at: datetime | None = None
    modified_at: datetime | None = None

    @model_validator(mode="after")
    def _tag_needs_extra(self) -> Self:
        """Refuse a tag on anything but an extra (a tag sent without a role is the server's to decide)."""
        if self.tag is not None and self.role != "extra":
            raise ValueError('a tag goes with role "extra" only')
        return self


class ItemIn(BaseModel):
    """One thing a source reports, with its releases."""
    key: str = Field(min_length=1)
    category: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str | None = None
    external_ids: dict[str, str] = {}
    links: list[str] = []
    fields: dict[str, Any] = {}
    releases: list[ReleaseIn] = []


class NoteIn(BaseModel):
    """Something an agent saw that a person may want to tidy, shown on the Folder check page.

    `kind` is "empty" (an empty folder) or "loose-file" (a file where folders are expected); other kinds are shown
    as they are. `path` is relative to the source's root; `message` is optional extra text.
    """
    path: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    message: str | None = None


class SnapshotIn(BaseModel):
    """Everything a source currently knows; replaces its earlier snapshot."""
    generated_at: datetime
    allow_empty: bool = False
    items: list[ItemIn]
    notes: list[NoteIn] = []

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
