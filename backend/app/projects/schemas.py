from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SourceKind = Literal["file", "pack", "session"]
SOURCE_KINDS = ("file", "pack", "session")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    description: Description = ""


class RevisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(strict=True, ge=1, le=2**31 - 1)


class ProjectPatch(RevisionInput):
    name: Name | None = None
    description: Description | None = None


class SourceIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: SourceKind
    source_id: str = Field(max_length=64)
    version: str = Field(max_length=96)
    mode: Literal["default", "fixed"] = "default"


class SourceReplacement(RevisionInput):
    sources: list[SourceIntent] = Field(max_length=100)
