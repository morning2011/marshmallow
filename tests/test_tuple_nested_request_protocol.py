"""Tests for the recursive load protocol of fixed-length composite records.

The upload API accepts *records* whose positional slots carry different
kinds of data (the position is the meaning contract):

* slot 0: a coordinate pair ``(latitude, longitude)`` (itself a ``Tuple``);
* slot 1: a metric reading (a scalar ``Float``);
* slot 2: an embedded auxiliary object (a ``Nested`` schema with its own
  field mappings).

A record is a ``fields.Tuple`` and such records are collected in a
``fields.List`` under the request's ``records`` key. Loading therefore crosses
several recursion boundaries at once:

    Schema field ``records`` (str key)
      -> ``List`` item index (int key: which outer record)
        -> ``Tuple`` position (int key: coordinate / metric / auxiliary)
          -> inner ``Tuple`` position (int key) or ``Nested`` field (str key)

The protocol under test follows the public documentation of
:class:`marshmallow.exceptions.ValidationError`:

* ``ValidationError.messages`` is the error tree. Collection and tuple
  levels are keyed by integer indices/positions; schema levels by field
  names. A structural rejection of a whole record (not a collection, wrong
  arity) is reported as a plain message list *at the list index*, whereas
  convertible-but-invalid slot content is reported as a position-keyed
  mapping at the same index. Callers can thus tell "the whole item is
  unacceptable" apart from "some positions are locally unusable".
* ``ValidationError.valid_data`` carries only the data that was actually
  successfully deserialized, at every failing layer. Failed positions and
  whole rejected items are omitted (collection results are compressed, not
  index-padded), so a residual coordinate fragment such as ``[2.0]`` must
  never be mistaken for a complete coordinate pair. Tests pin this exact
  shape rather than filling gaps with unconverted input.

The second half protects declaration reuse: the same composite field
declaration bound to two different Schemas must produce independent bound
field trees, independent read/write configuration and independent internal
attribute mappings.
"""

import json
from types import SimpleNamespace

import pytest

from marshmallow import EXCLUDE, Schema, ValidationError, fields

# ---------------------------------------------------------------------------
# Domain schemas and the canonical composite record declaration
# ---------------------------------------------------------------------------


class AuxiliaryObjectSchema(Schema):
    """Embedded auxiliary object attached to a record's fixed slot."""

    tag = fields.String()
    seq = fields.Integer()


class MappedAuxiliaryObjectSchema(Schema):
    """Same auxiliary object with wire names mapped to internal attributes."""

    tag = fields.String(attribute="label")
    seq = fields.Integer(attribute="sequence")


def build_position_record(*, nested_schema=AuxiliaryObjectSchema, **tuple_kwargs):
    """Build the fixed-length record declaration.

    Position order is part of the interface: slot 0 is the coordinate pair,
    slot 1 the metric value and slot 2 the embedded auxiliary object.
    """
    return fields.Tuple(
        (
            fields.Tuple((fields.Float(), fields.Float())),
            fields.Float(),
            fields.Nested(nested_schema),
        ),
        **tuple_kwargs,
    )


class UploadRequestSchema(Schema):
    """Request body for the upload endpoint: a batch of positional records."""

    batch_id = fields.String()
    records = fields.List(build_position_record())


# A single composite declaration instance shared by two endpoint schemas.
# Binding copies the field tree per schema (and per schema instance), so the
# shared declaration itself must stay unbound and unconfigured.
shared_record_declaration = build_position_record(
    nested_schema=MappedAuxiliaryObjectSchema
)


class WriteUploadSchema(Schema):
    """Ingest endpoint reusing the shared record declaration."""

    record = shared_record_declaration


class ReadArchiveSchema(Schema):
    """Archive/read endpoint reusing the very same record declaration."""

    record = shared_record_declaration


# ---------------------------------------------------------------------------
# Fixture payloads
# ---------------------------------------------------------------------------

GOOD_RECORD = [[1.0, 2.0], 3.5, {"tag": "probe-a", "seq": 1}]

# Record at index 1 has the right arity but fails conversion at every layer:
# coordinate pair first component, metric scalar and the nested auxiliary's
# integer field. The valid longitude and the auxiliary tag survive as
# local residual data.
MIXED_RECORD = [
    ["bad-latitude", 2.0],
    "not-a-number",
    {"tag": "partial-tag", "seq": "not-an-int"},
]

# Record at index 2 is structurally illegal: the fixed record needs 3 slots.
WRONG_LENGTH_RECORD = [[3.0, 4.0], 7.0]

# Record at index 3 is not a collection at all.
NON_COLLECTION_RECORD = "compact-record"

FAILURE_PAYLOAD = {
    "batch_id": "B-007",
    "records": [
        GOOD_RECORD,
        MIXED_RECORD,
        WRONG_LENGTH_RECORD,
        NON_COLLECTION_RECORD,
    ],
}

# What a fully successful record loads to: nested containers become native
# tuples/dicts and numeric strings/numbers become their converted types.
GOOD_LOADED_RECORD = ((1.0, 2.0), 3.5, {"tag": "probe-a", "seq": 1})

# Residual of MIXED_RECORD as carried by the Tuple's valid_data: the inner
# coordinate Tuple only retained its valid second component (a list, because
# the partial Tuple raises before converting its result to a tuple), the
# failed metric slot contributes nothing, and the Nested auxiliary only
# retained the successfully converted tag.
MIXED_RECORD_RESIDUAL = [[2.0], {"tag": "partial-tag"}]


class TestRecursiveTupleNestedProtocol:
    """Tuple + Nested recursion through request loading."""

    def test_valid_request_loads_records_according_to_position_contract(self):
        payload = {
            "batch_id": "B-001",
            "records": [
                GOOD_RECORD,
                [[12.5, 45.25], 23.75, {"tag": "probe-b", "seq": 2}],
            ],
        }

        result = UploadRequestSchema().load(payload)

        assert result["batch_id"] == "B-001"
        assert isinstance(result["records"], list)
        assert len(result["records"]) == 2

        first = result["records"][0]
        # The outer fixed-length record is a tuple of exactly three slots.
        assert isinstance(first, tuple)
        assert len(first) == 3

        coordinate, metric, auxiliary = first
        # Slot 0: coordinate pair -- two converted floats, in latitude,
        # longitude order (business meaning comes from the position).
        assert isinstance(coordinate, tuple)
        assert coordinate == (1.0, 2.0)
        assert all(isinstance(component, float) for component in coordinate)
        # Slot 1: metric reading.
        assert metric == 3.5
        assert isinstance(metric, float)
        # Slot 2: embedded auxiliary object loaded through its Nested schema.
        assert auxiliary == {"tag": "probe-a", "seq": 1}
        assert isinstance(auxiliary["seq"], int)

        second = result["records"][1]
        assert second[0] == (12.5, 45.25)
        assert second[1] == 23.75
        assert second[2] == {"tag": "probe-b", "seq": 2}

    def test_successful_load_then_dump_round_trips_positional_structure(self):
        schema = UploadRequestSchema()
        loaded = schema.load({"records": [GOOD_RECORD]})

        dumped = schema.dump(loaded)

        # Dump restores the positional structure; Tuple serializes back to
        # Python tuples (which become JSON arrays on the wire via dumps).
        assert isinstance(dumped["records"], list)
        record = dumped["records"][0]
        assert isinstance(record, tuple)
        assert isinstance(record[0], tuple)
        assert dumped["records"] == [
            ((1.0, 2.0), 3.5, {"tag": "probe-a", "seq": 1})
        ]

    def test_structural_tuple_failures_are_whole_item_rejections(self):
        record = build_position_record()

        # Wrong arity is a structure-level judgement, made before any slot
        # is converted. It must not produce partial valid_data.
        with pytest.raises(ValidationError) as excinfo:
            record.deserialize(["only", "two"])
        error = excinfo.value
        assert error.messages == ["Length must be 3."]
        assert error.valid_data is None

        # A non-collection value cannot be positioned at all.
        with pytest.raises(ValidationError) as excinfo:
            record.deserialize("compact-record")
        error = excinfo.value
        assert error.messages == ["Not a valid tuple."]
        assert error.valid_data is None

    def test_tuple_position_errors_are_keyed_by_position_without_padding(self):
        record = build_position_record()

        with pytest.raises(ValidationError) as excinfo:
            record.deserialize(MIXED_RECORD)

        error = excinfo.value
        # Error tree keeps every layer's location: outer tuple position ->
        # inner tuple position / nested schema field.
        assert error.messages == {
            0: {0: ["Not a valid number."]},
            1: ["Not a valid number."],
            2: {"seq": ["Not a valid integer."]},
        }
        # valid_data holds only converted pieces, in encounter order; the
        # failed metric slot is not replaced by None or by its raw input.
        assert error.valid_data == MIXED_RECORD_RESIDUAL
        assert error.valid_data is not MIXED_RECORD

    def test_nested_field_error_and_partial_data_stay_inside_tuple_position(self):
        record = fields.Tuple(
            (
                fields.Float(),
                fields.Nested(AuxiliaryObjectSchema),
            )
        )
        raw = [4.2, {"tag": "keep", "seq": "bad"}]

        with pytest.raises(ValidationError) as excinfo:
            record.deserialize(raw)

        error = excinfo.value
        assert error.messages == {1: {"seq": ["Not a valid integer."]}}
        # Slot 0 converted cleanly; the nested slot retained its valid tag.
        assert error.valid_data == [4.2, {"tag": "keep"}]

    def test_list_locates_each_record_by_index_in_the_error_tree(self):
        records_field = fields.List(build_position_record())

        with pytest.raises(ValidationError) as excinfo:
            records_field.deserialize(FAILURE_PAYLOAD["records"])

        error = excinfo.value
        assert error.messages == {
            1: {
                0: {0: ["Not a valid number."]},
                1: ["Not a valid number."],
                2: {"seq": ["Not a valid integer."]},
            },
            2: ["Length must be 3."],
            3: ["Not a valid tuple."],
        }
        # Index 0 is fully valid; index 1 contributes its compressed residual;
        # the two whole-item rejections contribute nothing.
        assert error.valid_data == [GOOD_LOADED_RECORD, MIXED_RECORD_RESIDUAL]

    def test_upload_schema_failure_response_keeps_all_layers_separate(self):
        schema = UploadRequestSchema()

        with pytest.raises(ValidationError) as excinfo:
            schema.load(FAILURE_PAYLOAD)

        error = excinfo.value

        # The raw request is preserved on the exception per the documented
        # ValidationError(data=...) contract.
        assert error.data == FAILURE_PAYLOAD

        messages = error.messages
        # The valid sibling field is untouched by the records failure.
        assert messages == {
            "records": {
                1: {
                    0: {0: ["Not a valid number."]},
                    1: ["Not a valid number."],
                    2: {"seq": ["Not a valid integer."]},
                },
                2: ["Length must be 3."],
                3: ["Not a valid tuple."],
            }
        }

        records_errors = messages["records"]

        # Whole-item structural rejections are message lists at the list
        # index ...
        assert isinstance(records_errors[2], list)
        assert records_errors[2] == ["Length must be 3."]
        assert isinstance(records_errors[3], list)
        assert records_errors[3] == ["Not a valid tuple."]

        # ... while content-level failures are position mappings at the same
        # index, so the two judgement layers are distinguishable to callers.
        content_errors = records_errors[1]
        assert isinstance(content_errors, dict)
        assert set(content_errors) == {0, 1, 2}

        # Documented valid_data protocol: only successfully deserialized data.
        assert error.valid_data == {
            "batch_id": "B-007",
            "records": [GOOD_LOADED_RECORD, MIXED_RECORD_RESIDUAL],
        }

    def test_partial_coordinate_residual_is_not_a_complete_coordinate(self):
        # The warning from the interface contract: residual data must not be
        # read as a complete position-defined coordinate.
        payload = {"records": [MIXED_RECORD]}

        with pytest.raises(ValidationError) as excinfo:
            UploadRequestSchema().load(payload)

        error = excinfo.value
        residual_record = error.valid_data["records"][0]

        # The residual record is the compressed partial Tuple (two surviving
        # contributions, not the declared three positions).
        assert isinstance(residual_record, list)
        assert len(residual_record) == 2

        residual_coordinate = residual_record[0]
        assert residual_coordinate == [2.0]
        assert len(residual_coordinate) != 2
        # The unconverted latitude string was never turned into a value and
        # is not present anywhere in the residual payload.
        assert "bad-latitude" not in str(error.valid_data)
        assert "not-a-number" not in str(error.valid_data)
        assert "not-an-int" not in str(error.valid_data)

        # The error tree, not the residual, is the source of positional truth:
        # coordinate slot 0 / inner position 0 failed.
        assert error.messages["records"][0][0] == {
            0: ["Not a valid number."],
        }

    def test_recursive_protocol_holds_for_json_uploads(self):
        json_payload = json.dumps(FAILURE_PAYLOAD)

        with pytest.raises(ValidationError) as excinfo:
            UploadRequestSchema().loads(json_payload)

        error = excinfo.value
        assert error.messages["records"][2] == ["Length must be 3."]
        assert error.messages["records"][3] == ["Not a valid tuple."]
        assert error.messages["records"][1][0] == {0: ["Not a valid number."]}
        assert error.messages["records"][1][2] == {
            "seq": ["Not a valid integer."]
        }
        assert error.valid_data == {
            "batch_id": "B-007",
            "records": [GOOD_LOADED_RECORD, MIXED_RECORD_RESIDUAL],
        }


class TestSharedCompositeDeclarationAcrossSchemas:
    """The same composite declaration bound to different Schemas stays independent."""

    def test_each_binding_owns_an_independent_field_tree(self):
        write_schema = WriteUploadSchema(load_only=("record",))
        read_schema = ReadArchiveSchema(dump_only=("record",))

        write_record = write_schema.fields["record"]
        read_record = read_schema.fields["record"]

        # Binding produces fresh field objects rather than reusing the
        # declaration or sharing a binding between schemas.
        assert write_record is not read_record
        assert write_record is not shared_record_declaration
        assert read_record is not shared_record_declaration
        assert write_record.tuple_fields is not read_record.tuple_fields

        write_aux = write_record.tuple_fields[2]
        read_aux = read_record.tuple_fields[2]
        assert write_aux is not read_aux
        assert write_aux.schema is not read_aux.schema

        # The shared declaration itself is never bound or configured by the
        # two schemas' binding process.
        assert shared_record_declaration.parent is None
        assert shared_record_declaration.name is None
        assert shared_record_declaration.load_only is False
        assert shared_record_declaration.dump_only is False
        assert shared_record_declaration.tuple_fields[2]._schema is None

    def test_read_write_configuration_is_independent_per_binding(self):
        write_schema = WriteUploadSchema(load_only=("record",))
        read_schema = ReadArchiveSchema(dump_only=("record",))

        write_record = write_schema.fields["record"]
        read_record = read_schema.fields["record"]

        # Each binding carries its own read/write role ...
        assert write_record.load_only is True
        assert write_record.dump_only is False
        assert read_record.dump_only is True
        assert read_record.load_only is False

        # ... and the role changes which direction the field participates in.
        assert "record" in write_schema.load_fields
        assert "record" not in write_schema.dump_fields
        assert "record" in read_schema.dump_fields
        assert "record" not in read_schema.load_fields

        # Functional directionality on the shared mapped declaration.
        payload = {
            "record": [[1.0, 2.0], 4.5, {"tag": "d1", "seq": 7}],
        }
        loaded = write_schema.load(payload)
        assert loaded["record"][2] == {"label": "d1", "sequence": 7}

        internal_object = SimpleNamespace(
            record=((1.0, 2.0), 4.5, SimpleNamespace(label="d1", sequence=7))
        )
        # Write-only binding omits the record from serialization.
        assert write_schema.dump(internal_object) == {}

        # Read-only binding does not accept the field on load; with EXCLUDE it
        # is simply dropped instead of raising for the unknown key.
        read_excluding = ReadArchiveSchema(dump_only=("record",), unknown=EXCLUDE)
        assert read_excluding.load(payload) == {}

        dumped = read_schema.dump(internal_object)
        assert dumped["record"] == ((1.0, 2.0), 4.5, {"tag": "d1", "seq": 7})

    def test_internal_attribute_mappings_are_independent_on_each_binding(self):
        write_schema = WriteUploadSchema()
        read_schema = ReadArchiveSchema()

        write_aux_fields = write_schema.fields["record"].tuple_fields[2].schema.fields
        read_aux_fields = read_schema.fields["record"].tuple_fields[2].schema.fields

        # The wire-name -> internal-attribute mapping is present on both
        # independent nested schema bindings.
        assert write_aux_fields["tag"].attribute == "label"
        assert write_aux_fields["seq"].attribute == "sequence"
        assert read_aux_fields["tag"].attribute == "label"
        assert read_aux_fields["seq"].attribute == "sequence"

        # Loading through the write binding maps external keys to internal
        # attribute names in the result.
        loaded = write_schema.load(
            {"record": [[9.0, 8.0], 1.25, {"tag": "warehouse", "seq": 11}]}
        )
        assert loaded["record"] == (
            (9.0, 8.0),
            1.25,
            {"label": "warehouse", "sequence": 11},
        )

        # Dumping through the read binding reads the internal attributes and
        # emits the public wire names, position structure intact.
        internal = SimpleNamespace(
            record=(
                (9.0, 8.0),
                1.25,
                SimpleNamespace(label="warehouse", sequence=11),
            )
        )
        assert read_schema.dump(internal) == {
            "record": ((9.0, 8.0), 1.25, {"tag": "warehouse", "seq": 11})
        }

    def test_binding_projections_and_mapping_mutations_do_not_leak(self):
        # A configured binding with a dotted projection into the embedded
        # auxiliary schema ...
        configured_write = WriteUploadSchema(
            load_only=("record", "record.tag"),
        )
        # ... and a fresh, unconfigured binding of the same declaration.
        fresh_read = ReadArchiveSchema()

        write_record = configured_write.fields["record"]
        read_record = fresh_read.fields["record"]

        write_aux_schema = write_record.tuple_fields[2].schema
        read_aux_schema = read_record.tuple_fields[2].schema

        # Dotted read/write options are projected onto THIS binding's nested
        # schema only (the path is "<tuple field>.<nested field>").
        assert write_aux_schema.load_only == {"tag"}
        assert read_aux_schema.load_only == set()
        assert read_aux_schema.dump_only == set()

        # Mutating one binding's copied attribute mapping or slot config must
        # not reach the other binding ...
        write_aux_schema.fields["seq"].attribute = "renamed_sequence"
        write_record.tuple_fields[1].load_only = True
        assert read_aux_schema.fields["seq"].attribute == "sequence"
        assert read_record.tuple_fields[1].load_only is False

        # ... and must not touch the shared declaration's own field tree.
        shared_aux_nested = shared_record_declaration.tuple_fields[2]
        assert shared_aux_nested._schema is None
        assert shared_record_declaration.tuple_fields[1].load_only is False


class TestSameDeclarationRecipeWithPerSchemaMappings:
    """The same declaration recipe bound with different outer configs."""

    def test_each_schema_uses_its_own_data_key_attribute_and_direction(self):
        class IngestEndpoint(Schema):
            record = build_position_record(
                nested_schema=MappedAuxiliaryObjectSchema,
                data_key="uploadRecord",
                load_only=True,
            )

        class ArchiveEndpoint(Schema):
            record = build_position_record(
                nested_schema=MappedAuxiliaryObjectSchema,
                data_key="archivedRecord",
                attribute="stored_record",
                dump_only=True,
            )

        ingest = IngestEndpoint()
        archive = ArchiveEndpoint()

        ingest_record = ingest.fields["record"]
        archive_record = archive.fields["record"]

        assert ingest_record.data_key == "uploadRecord"
        assert ingest_record.attribute is None
        assert ingest_record.load_only is True
        assert archive_record.data_key == "archivedRecord"
        assert archive_record.attribute == "stored_record"
        assert archive_record.dump_only is True

        # Ingest: external data key is read; the loaded dict keeps the schema
        # field name, while the nested mapping renames auxiliary attributes.
        loaded = ingest.load(
            {"uploadRecord": [[1.0, 2.0], 4.5, {"tag": "d1", "seq": 7}]}
        )
        assert loaded == {
            "record": ((1.0, 2.0), 4.5, {"label": "d1", "sequence": 7})
        }
        assert ingest.dump(
            SimpleNamespace(
                record=(
                    (1.0, 2.0),
                    4.5,
                    SimpleNamespace(label="d1", sequence=7),
                )
            )
        ) == {}

        # Archive: the outer attribute tells dump where the record lives on
        # the internal object; data_key names the emitted wire key.
        archived_object = SimpleNamespace(
            stored_record=(
                (1.0, 2.0),
                4.5,
                SimpleNamespace(label="d1", sequence=7),
            )
        )
        assert archive.dump(archived_object) == {
            "archivedRecord": ((1.0, 2.0), 4.5, {"tag": "d1", "seq": 7})
        }
        assert (
            archive.load(
                {"archivedRecord": [[1.0, 2.0], 4.5, {"tag": "d1", "seq": 7}]},
                unknown=EXCLUDE,
            )
            == {}
        )
