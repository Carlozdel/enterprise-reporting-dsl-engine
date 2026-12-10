"""What a master file and an access file say, once parsed."""

from dataclasses import dataclass
from pathlib import Path

from ..formats import Actual, Usage


@dataclass(frozen=True)
class Field:
    """A real column in the source."""

    name: str
    alias: str
    """The column's name in the source, exactly as written there."""
    usage: Usage
    actual: Actual
    line: int
    missing: bool = False
    title: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class Define:
    """A virtual field, calculated for each row."""

    name: str
    usage: Usage
    expression: str
    line: int
    missing: bool = False
    title: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class Segment:
    name: str
    segtype: str
    line: int
    parent: str | None = None
    description: str | None = None
    fields: tuple[Field, ...] = ()
    defines: tuple[Define, ...] = ()

    @property
    def items(self) -> tuple[Field | Define, ...]:
        """Real and virtual fields."""
        return (*self.fields, *self.defines)

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name.upper()), None)


@dataclass(frozen=True)
class Master:
    """A .mas file: the logical description of a data source."""

    path: Path
    name: str
    suffix: str
    line: int
    description: str | None = None
    segments: tuple[Segment, ...] = ()

    def segment(self, name: str) -> Segment | None:
        return next((s for s in self.segments if s.name == name.upper()), None)


@dataclass(frozen=True)
class AccessSegment:
    """Where one segment's rows are stored."""

    name: str
    table: str
    connection: str
    line: int
    keys: tuple[str, ...] | int = 0
    """Key field names, or how many of the segment's first fields form the key."""
    parent_fields: tuple[str, ...] = ()
    """KEYFLD: fields in the parent segment that join to child_fields."""
    child_fields: tuple[str, ...] = ()
    """IXFLD: the matching fields in this segment."""

    def key_fields(self, segment: Segment) -> tuple[str, ...]:
        if isinstance(self.keys, int):
            return tuple(f.name for f in segment.fields[: self.keys])
        return self.keys


@dataclass(frozen=True)
class Access:
    """An .acx file: the physical location of a data source."""

    path: Path
    segments: tuple[AccessSegment, ...] = ()

    def segment(self, name: str) -> AccessSegment | None:
        return next((s for s in self.segments if s.name == name.upper()), None)
