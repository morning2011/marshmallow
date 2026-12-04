"""Exception classes for marshmallow-related errors."""

from __future__ import annotations

import typing
from dataclasses import dataclass

# Key used for schema-level validation errors
SCHEMA = "_schema"


class MarshmallowError(Exception):
    """Base class for all marshmallow-related errors."""


class ValidationError(MarshmallowError):
    """Raised when validation fails on a field or schema.

    Validators and custom fields should raise this exception.

    :param message: An error message, list of error messages, or dict of
        error messages. If a dict, the keys are subitems and the values are error messages.
    :param field_name: Field name to store the error on.
        If `None`, the error is stored as schema-level error.
    :param data: Raw input data.
    :param valid_data: Valid (de)serialized data.
    """

    def __init__(
        self,
        message: str | list | dict,
        field_name: str = SCHEMA,
        data: typing.Mapping[str, typing.Any]
        | typing.Iterable[typing.Mapping[str, typing.Any]]
        | None = None,
        valid_data: list[dict[str, typing.Any]] | dict[str, typing.Any] | None = None,
        **kwargs,
    ):
        self.messages = [message] if isinstance(message, (str, bytes)) else message
        self.field_name = field_name
        self.data = data
        self.valid_data = valid_data
        self.kwargs = kwargs
        super().__init__(message)

    def normalized_messages(self):
        if self.field_name == SCHEMA and isinstance(self.messages, dict):
            return self.messages
        return {self.field_name: self.messages}

    @property
    def messages_dict(self) -> dict[str, typing.Any]:
        if not isinstance(self.messages, dict):
            raise TypeError(
                "cannot access 'messages_dict' when 'messages' is of type "
                + type(self.messages).__name__
            )
        return self.messages


class RegistryError(NameError):
    """Raised when an invalid operation is performed on the serializer
    class registry.
    """


class StringNotCollectionError(MarshmallowError, TypeError):
    """Raised when a string is passed when a list of strings is expected."""


class FieldInstanceResolutionError(MarshmallowError, TypeError):
    """Raised when schema to instantiate is neither a Schema class nor an instance."""


@dataclass(frozen=True)
class FieldConflictSource:
    """A field that takes part in a binding-time key or attribute conflict.

    :param field_name: The name under which the field is declared on the schema.
    :param data_key: The explicit external alias (the key used in ``dump`` output
        and ``load`` input), or `None` if the field name is used instead.
    :param attribute: The explicit internal attribute (the attribute read by
        ``dump`` and written by ``load``), or `None` if the field name is used
        instead.
    :param load_only: Whether the field is write-only (deserialization only).
    :param dump_only: Whether the field is read-only (serialization only).
    """

    field_name: str
    data_key: str | None = None
    attribute: str | None = None
    load_only: bool = False
    dump_only: bool = False

    @property
    def external_name(self) -> str:
        """Name used in serialized output and in deserialization input."""
        return self.data_key if self.data_key is not None else self.field_name

    @property
    def internal_name(self) -> str:
        """Name of the attribute read on dump and written on load."""
        return self.attribute or self.field_name

    @property
    def direction(self) -> str:
        """Human-readable description of the field's read/write directions."""
        if self.load_only and self.dump_only:  # pragma: no cover - unusual
            return "disabled (load_only=True and dump_only=True)"
        if self.dump_only:
            return "read-only (dump_only=True)"
        if self.load_only:
            return "write-only (load_only=True)"
        return "bidirectional (neither load_only nor dump_only)"


@dataclass(frozen=True)
class FieldConflict:
    """Diagnostic information about a single binding-time conflict.

    A conflict occurs either when several fields that are serialized map to the
    same external ``data_key``, or when several fields that are deserialized map
    to the same internal ``attribute``.

    :param kind: ``"data_key"`` for an external alias conflict or
        ``"attribute"`` for an internal attribute conflict.
    :param key: The conflicting external key or internal attribute.
    :param operation: ``"dump"`` or ``"load"``, i.e. the operation whose
        behavior is affected by the conflict.
    :param sources: The fields that actively take part in the conflict (two or
        more fields).
    :param excluded_sources: Fields that use the same key/attribute but are
        excluded from ``operation`` because they are ``load_only`` (for
        ``data_key`` conflicts) or ``dump_only`` (for ``attribute`` conflicts).
    """

    kind: str
    key: str
    operation: str
    sources: tuple[FieldConflictSource, ...]
    excluded_sources: tuple[FieldConflictSource, ...] = ()

    @property
    def field_names(self) -> tuple[str, ...]:
        """Names of the fields actively involved in the conflict."""
        return tuple(source.field_name for source in self.sources)

    def describe(self, index: int | None = None) -> str:
        """Return a human-readable, multi-line description of the conflict."""
        if self.kind == "data_key":
            target = f"external key {self.key!r} affecting dump (serialization)"
            impact = (
                f"Each of these fields writes external key {self.key!r} when "
                "dumping, so the field that is dumped last overwrites the "
                "others and earlier values are lost. Loading is not affected "
                "by this collision: the same input key may be read into the "
                "different internal attributes of these fields."
            )
            excluded_reason = "write-only (load_only=True)"
            excluded_impact = (
                f"it is skipped during dump and does not take part in this "
                f"collision; it is still read from external key {self.key!r} "
                "when loading"
            )
        else:
            target = f"internal attribute {self.key!r} affecting load (deserialization)"
            impact = (
                f"Each of these fields writes internal attribute {self.key!r} "
                "when loading, so the field that is loaded last overwrites the "
                "others and earlier values are lost. Dumping is not affected "
                "by this collision: the same internal attribute may be read "
                "into the different external keys of these fields."
            )
            excluded_reason = "read-only (dump_only=True)"
            excluded_impact = (
                f"it is skipped during load and does not take part in this "
                f"collision; it still reads internal attribute {self.key!r} "
                "when dumping"
            )

        prefix = f"Conflict {index}: " if index is not None else ""
        lines = [f"{prefix}{self.kind} collision on {target}."]
        lines.append("  Fields involved:")
        for source in self.sources:
            external = (
                f"external key {source.external_name!r} (implicit from field name)"
                if source.data_key is None
                else f"external key {source.external_name!r} (data_key={source.data_key!r})"
            )
            internal = (
                f"internal attribute {source.internal_name!r} (implicit from field name)"
                if source.attribute is None
                else f"internal attribute {source.internal_name!r} (attribute={source.attribute!r})"
            )
            lines.append(
                f"    - field {source.field_name!r}: {external}, {internal}; "
                f"{source.direction}"
            )
        lines.append(f"  Impact: {impact}")
        lines.extend(
            f"  Not affected: field {source.field_name!r} also maps to "
            f"{self.kind} {self.key!r} but is {excluded_reason}, so "
            f"{excluded_impact}."
            for source in self.excluded_sources
        )
        return "\n".join(lines)


class FieldConflictError(ValueError):
    """Raised when fields bound to a schema have colliding keys or attributes.

    The exception carries structured :class:`FieldConflict` diagnostics in
    ``conflicts`` so that tooling can locate the fields and aliases involved
    without parsing the error message.

    :param message: The full, human-readable error message.
    :param conflicts: The structured conflicts that caused the error.
    """

    def __init__(
        self, message: str, conflicts: typing.Iterable[FieldConflict] = ()
    ) -> None:
        self.conflicts: tuple[FieldConflict, ...] = tuple(conflicts)
        super().__init__(message)

    @property
    def field_names(self) -> tuple[str, ...]:
        """Names of all fields actively involved in any of the conflicts."""
        return tuple(
            name for conflict in self.conflicts for name in conflict.field_names
        )
