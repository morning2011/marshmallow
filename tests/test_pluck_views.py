"""Unit tests for the shared-schema detail / compact (``Pluck``) view contract.

A single server-side :class:`marshmallow.Schema` definition backs two
serialization views:

* the **detail** view uses :class:`marshmallow.fields.Nested` and exchanges the
  complete nested object (every read/write field of the shared schema);
* the **compact** view uses :class:`marshmallow.fields.Pluck` and puts one
  writable field on the wire as a scalar (or a list of scalars).

The compact wire value must still be restored into the shared field's internal
structure on input, so the original field conversion (e.g. ``Int``) and
validators run unchanged. External ``data_key`` aliases are wire-only names and
must never become attributes of the loaded business object. Errors in
collections keep the same index / nested-field diagnostic attribution as the
detail view, including marshmallow's per-item ``valid_data`` locality.

These tests are written against the public serialization documentation
(``docs/nesting.rst``: a Pluck scalar loads back as ``{plucked_field: value}``)
and the interface contract described by the task. The shared class definition
and schema instances passed to the fields must stay independently bound so that
choosing the Pluck projection never narrows the detail view or changes the
other view's constraints.
"""

import pytest

from marshmallow import Schema, fields, post_load, validate
from marshmallow.exceptions import ValidationError

# ---------------------------------------------------------------------------
# The one shared server-side nested schema. It declares the internal attribute
# name (``attribute``), the external wire alias (``data_key``), conversion and
# validation for the field that the compact view projects, plus sibling fields
# that only the detail view exposes.
# ---------------------------------------------------------------------------


class MemberSchema(Schema):
    member_id = fields.Int(
        attribute="id",
        data_key="memberId",
        required=True,
        validate=validate.Range(min=1),
    )
    display_name = fields.Str(
        attribute="name",
        data_key="displayName",
        validate=validate.Length(min=1, max=64),
    )
    nickname = fields.Str()


# Detail endpoint: full nested object, single and collection forms.
class MemberDetailSchema(Schema):
    member = fields.Nested(MemberSchema)


class MemberDetailListSchema(Schema):
    members = fields.Nested(MemberSchema, many=True)


# Compact endpoint: only the shared ``member_id`` value is exposed, single and
# collection forms. ``Pluck`` is a ``Nested`` projection with
# ``only=("member_id",)``.
class MemberCompactSchema(Schema):
    member_id = fields.Pluck(MemberSchema, "member_id")


class MemberCompactListSchema(Schema):
    member_ids = fields.Pluck(MemberSchema, "member_id", many=True)


# Shared, deterministic bad collection payloads. The detail payload uses the
# full nested shape; the compact payload uses the projected scalars. The two
# failing records exercise conversion (index 1) and a field validator (index 2).
BAD_DETAIL_MEMBERS = [
    {"memberId": 1},
    {"memberId": "not-an-integer"},
    {"memberId": -3},
]
BAD_COMPACT_IDS = [1, "not-an-integer", -3]

SHARED_FIELD_ERRORS = {
    1: {"memberId": ["Not a valid integer."]},
    2: {"memberId": ["Must be greater than or equal to 1."]},
}
SHARED_FIELD_PARTIAL_DATA = [{"id": 1}, {}, {}]


class TestDualViewLoading:
    """Compact input is rebuilt through the shared nested schema."""

    def test_compact_load_restores_internal_structure_and_runs_conversion(self):
        loaded = MemberCompactSchema().load({"member_id": "42"})

        # The scalar is wrapped under the external alias the shared field reads
        # (``memberId``), converted by ``Int`` and stored under the internal
        # attribute (``id``).
        assert loaded == {"member_id": {"id": 42}}
        assert isinstance(loaded["member_id"]["id"], int)
        # The external alias never survives into the loaded business data.
        assert "memberId" not in loaded["member_id"]

    def test_detail_load_exchanges_the_full_nested_object(self):
        loaded = MemberDetailSchema().load(
            {"member": {"memberId": "42", "displayName": "Ada", "nickname": "Ada"}}
        )
        assert loaded == {"member": {"id": 42, "name": "Ada", "nickname": "Ada"}}

    def test_compact_and_detail_load_agree_on_common_writable_content(self):
        raw_value = "42"

        via_compact = MemberCompactSchema().load({"member_id": raw_value})["member_id"]
        via_detail = MemberDetailSchema().load({"member": {"memberId": raw_value}})[
            "member"
        ]
        via_shared_schema = MemberSchema().load({"memberId": raw_value})

        assert via_compact == via_detail == via_shared_schema == {"id": 42}

    def test_compact_runs_the_shared_field_validator(self):
        with pytest.raises(ValidationError) as exc_info:
            MemberCompactSchema().load({"member_id": -3})

        assert exc_info.value.messages == {
            "member_id": {"memberId": ["Must be greater than or equal to 1."]}
        }

    def test_compact_accepts_values_that_detail_shared_field_accepts(self):
        for raw in ("1", 1, 25):
            assert MemberCompactSchema().load({"member_id": raw}) == {
                "member_id": {"id": int(raw)}
            }


class TestDualViewSerializationAndRoundTrip:
    """Projection output matches the detail view's plucked value; round-trips
    stay inside the information scope the Pluck projection retains."""

    def test_compact_dump_projects_the_same_value_as_detail(self):
        record = {"id": 42, "name": "Ada", "nickname": "Ada Jr."}

        detail_dump = MemberDetailSchema().dump({"member": record})
        compact_dump = MemberCompactSchema().dump({"member_id": record})

        assert detail_dump == {
            "member": {
                "memberId": 42,
                "displayName": "Ada",
                "nickname": "Ada Jr.",
            }
        }
        assert compact_dump == {"member_id": 42}
        # The compact scalar is exactly the value of the shared field inside the
        # detail view's complete nested object.
        assert compact_dump["member_id"] == detail_dump["member"]["memberId"]

    def test_compact_round_trip_reconstructs_only_the_projected_field(self):
        wire = {"member_id": "42"}

        loaded = MemberCompactSchema().load(wire)
        # Information-retention scope of the projection: only the plucked field
        # is restored (under its internal attribute name); sibling fields are
        # neither required nor reconstructed by the compact view.
        assert loaded == {"member_id": {"id": 42}}
        assert set(loaded["member_id"]) == {"id"}

        redumped = MemberCompactSchema().dump(loaded)
        assert redumped == {"member_id": 42}

    def test_detail_round_trip_preserves_every_shared_field(self):
        schema = MemberDetailSchema()
        wire = {"member": {"memberId": "42", "displayName": "Ada", "nickname": "Ada"}}

        loaded = schema.load(wire)
        assert loaded == {"member": {"id": 42, "name": "Ada", "nickname": "Ada"}}

        assert schema.dump(loaded) == {
            "member": {"memberId": 42, "displayName": "Ada", "nickname": "Ada"}
        }

    def test_list_views_dump_and_load_consistently(self):
        records = [
            {"id": 1, "name": "Ada", "nickname": "A"},
            {"id": 2, "name": "Bob", "nickname": "B"},
            {"id": 3, "name": "Cyd", "nickname": "C"},
        ]

        compact_dump = MemberCompactListSchema().dump({"member_ids": records})
        detail_dump = MemberDetailListSchema().dump({"members": records})

        assert compact_dump == {"member_ids": [1, 2, 3]}
        assert [item["memberId"] for item in detail_dump["members"]] == [1, 2, 3]
        assert compact_dump["member_ids"] == [
            item["memberId"] for item in detail_dump["members"]
        ]

        compact_loaded = MemberCompactListSchema().load({"member_ids": ["1", 2, 3]})
        detail_loaded = MemberDetailListSchema().load(
            {"members": [{"memberId": "1"}, {"memberId": 2}, {"memberId": 3}]}
        )
        assert compact_loaded == {"member_ids": [{"id": 1}, {"id": 2}, {"id": 3}]}
        assert detail_loaded == {"members": [{"id": 1}, {"id": 2}, {"id": 3}]}

        # Compact round-trip on its own wire shape.
        assert MemberCompactListSchema().dump(compact_loaded) == {
            "member_ids": [1, 2, 3]
        }


class TestPublicDocumentationContract:
    """The behavior documented in ``docs/nesting.rst`` for ``Pluck``:

    serialized compact data is a scalar (or a list of scalars), while loading
    restores the projected nested field structure.
    """

    def test_docs_style_pluck_scalar_and_list_round_trip(self):
        class UserSchema(Schema):
            name = fields.Str()
            email = fields.Email()

        class UserFeedSchema(Schema):
            name = fields.Str()
            email = fields.Email()
            # The same shared UserSchema definition backs the detail fields
            # above and the compact Pluck projection below.
            friend_names = fields.Pluck(UserSchema, "name", many=True)
            contact_name = fields.Pluck(UserSchema, "name")

        steve = type("User", (), {"name": "Steve", "email": "steve@example.com"})()
        mike = type("User", (), {"name": "Mike", "email": "mike@example.com"})()
        joe = type("User", (), {"name": "Joe", "email": "joe@example.com"})()
        feed = UserFeedSchema()

        dumped = feed.dump(
            {
                "name": "Steve",
                "email": "steve@example.com",
                "friend_names": [mike, joe],
                "contact_name": steve,
            }
        )
        assert dumped == {
            "name": "Steve",
            "email": "steve@example.com",
            "friend_names": ["Mike", "Joe"],
            "contact_name": "Steve",
        }

        # Loading the compact wire form restores the nested structure that the
        # Pluck projection owns (only the projected ``name`` field).
        loaded = feed.load(
            {
                "name": "Steve",
                "email": "steve@example.com",
                "friend_names": ["Mike", "Joe"],
                "contact_name": "Steve",
            }
        )
        assert loaded == {
            "name": "Steve",
            "email": "steve@example.com",
            "friend_names": [{"name": "Mike"}, {"name": "Joe"}],
            "contact_name": {"name": "Steve"},
        }


class TestListErrorAttributionParity:
    """Collection failures must be attributed at the same index and nested
    field diagnostic path in both views."""

    def test_error_hierarchy_is_identical_for_the_shared_field(self):
        with pytest.raises(ValidationError) as detail_exc:
            MemberDetailListSchema().load({"members": BAD_DETAIL_MEMBERS})
        with pytest.raises(ValidationError) as compact_exc:
            MemberCompactListSchema().load({"member_ids": BAD_COMPACT_IDS})

        detail_errors = detail_exc.value.messages
        compact_errors = compact_exc.value.messages

        assert detail_errors == {"members": SHARED_FIELD_ERRORS}
        assert compact_errors == {"member_ids": SHARED_FIELD_ERRORS}
        # The attribution *inside* each collection item is the same nested
        # field alias hierarchy in both views.
        assert detail_errors["members"] == compact_errors["member_ids"]

    def test_partial_valid_data_keeps_library_locality(self):
        with pytest.raises(ValidationError) as detail_exc:
            MemberDetailListSchema().load({"members": BAD_DETAIL_MEMBERS})
        with pytest.raises(ValidationError) as compact_exc:
            MemberCompactListSchema().load({"member_ids": BAD_COMPACT_IDS})

        assert detail_exc.value.valid_data == {"members": SHARED_FIELD_PARTIAL_DATA}
        assert compact_exc.value.valid_data == {"member_ids": SHARED_FIELD_PARTIAL_DATA}
        assert (
            detail_exc.value.valid_data["members"]
            == compact_exc.value.valid_data["member_ids"]
            == SHARED_FIELD_PARTIAL_DATA
        )
        # The successfully converted first item retains its local data even
        # though the whole collection load fails.
        assert compact_exc.value.valid_data["member_ids"][0] == {"id": 1}

    def test_validate_returns_the_same_diagnostics(self):
        detail_errors = MemberDetailListSchema().validate(
            {"members": BAD_DETAIL_MEMBERS}
        )
        compact_errors = MemberCompactListSchema().validate(
            {"member_ids": BAD_COMPACT_IDS}
        )

        assert detail_errors == {"members": SHARED_FIELD_ERRORS}
        assert compact_errors == {"member_ids": SHARED_FIELD_ERRORS}
        assert detail_errors["members"] == compact_errors["member_ids"]

    def test_list_composed_with_list_field_has_same_attribution(self):
        # The alternative, documented collection composition
        # ``fields.List(fields.Pluck(...))`` must preserve the same hierarchy.
        class CompactListComposedSchema(Schema):
            member_ids = fields.List(fields.Pluck(MemberSchema, "member_id"))

        with pytest.raises(ValidationError) as exc_info:
            CompactListComposedSchema().load({"member_ids": [1, "not-an-integer", -3]})

        assert exc_info.value.messages == {"member_ids": SHARED_FIELD_ERRORS}
        assert exc_info.value.valid_data == {"member_ids": SHARED_FIELD_PARTIAL_DATA}


class TestSharedDefinitionAndBindingProtection:
    """Using the Pluck projection must not mutate the shared Schema definition,
    its field surface, or the detail view's read/write constraints."""

    def test_compact_projection_is_scoped_to_the_plucked_field(self):
        pluck = MemberCompactSchema().fields["member_id"]
        projected = pluck.schema

        assert projected.only == {"member_id"}
        assert list(projected.fields) == ["member_id"]
        assert projected.fields["member_id"].data_key == "memberId"
        assert projected.fields["member_id"].attribute == "id"

    def test_detail_nested_schema_retains_the_full_field_surface(self):
        nested = MemberDetailSchema().fields["member"]
        full_schema = nested.schema

        assert full_schema.only is None
        assert set(full_schema.fields) == {
            "member_id",
            "display_name",
            "nickname",
        }
        # The detail binding still carries every shared writable field.
        assert set(full_schema.load_fields) == set(full_schema.fields)
        assert set(full_schema.dump_fields) == set(full_schema.fields)

    def test_shared_class_definition_remains_intact_after_all_views_used(self):
        # Exercise every view (and the projected schema resolution) before
        # inspecting the shared definition.
        MemberCompactSchema().load({"member_id": "1"})
        MemberCompactListSchema().load({"member_ids": [1, 2]})
        MemberDetailSchema().load({"member": {"memberId": "1", "displayName": "Ada"}})
        MemberDetailListSchema().load({"members": [{"memberId": 1}, {"memberId": 2}]})
        MemberCompactSchema().dump({"member_id": {"id": 1}})
        MemberDetailSchema().dump({"member": {"id": 1, "name": "Ada"}})

        declared = MemberSchema._declared_fields
        assert set(declared) == {"member_id", "display_name", "nickname"}
        assert declared["member_id"].data_key == "memberId"
        assert declared["member_id"].attribute == "id"
        assert declared["member_id"].required is True
        assert declared["display_name"].data_key == "displayName"
        assert declared["display_name"].attribute == "name"

        shared = MemberSchema()
        assert shared.only is None
        assert set(shared.fields) == {"member_id", "display_name", "nickname"}

        # The shared schema remains fully usable on its own after the projections.
        assert shared.load(
            {"memberId": "7", "displayName": "Grace", "nickname": "G"}
        ) == {"id": 7, "name": "Grace", "nickname": "G"}
        assert shared.dump({"id": 7, "name": "Grace", "nickname": "G"}) == {
            "memberId": 7,
            "displayName": "Grace",
            "nickname": "G",
        }

    def test_compact_view_does_not_evaluate_sibling_required_constraints(self):
        # A sibling field is required by the shared definition but is excluded
        # from the Pluck projection, so the compact view must not enforce it.
        class StrictMemberSchema(Schema):
            member_id = fields.Int(attribute="id", data_key="memberId", required=True)
            display_name = fields.Str(
                attribute="name", data_key="displayName", required=True
            )

        class StrictDetailSchema(Schema):
            member = fields.Nested(StrictMemberSchema)

        class StrictCompactSchema(Schema):
            member_id = fields.Pluck(StrictMemberSchema, "member_id")

        assert StrictCompactSchema().load({"member_id": "7"}) == {
            "member_id": {"id": 7}
        }

        # The detail view still enforces the complete shared contract.
        with pytest.raises(ValidationError) as detail_exc:
            StrictDetailSchema().load({"member": {"memberId": "7"}})
        assert detail_exc.value.messages == {
            "member": {"displayName": ["Missing data for required field."]}
        }
        assert StrictDetailSchema().load(
            {"member": {"memberId": "7", "displayName": "Ada"}}
        ) == {"member": {"id": 7, "name": "Ada"}}

        # The shared class definition itself still carries the constraint.
        with pytest.raises(ValidationError) as shared_exc:
            StrictMemberSchema().load({"memberId": "7"})
        assert shared_exc.value.messages == {
            "displayName": ["Missing data for required field."]
        }


class TestExternalAliasNeverBecomesObjectAttribute:
    """A ``data_key`` is a wire alias; loaded objects are built from the
    internal ``attribute`` names."""

    def test_post_load_object_has_internal_attributes_only(self):
        class MemberObject:
            def __init__(self, **values):
                self.__dict__.update(values)

        class ObjectMemberSchema(Schema):
            member_id = fields.Int(attribute="id", data_key="memberId", required=True)
            display_name = fields.Str(attribute="name", data_key="displayName")

            @post_load
            def build_member(self, data, **kwargs):
                return MemberObject(**data)

        class ObjectCompactSchema(Schema):
            member = fields.Pluck(ObjectMemberSchema, "member_id")

        compact_member = ObjectCompactSchema().load({"member": "42"})["member"]
        assert isinstance(compact_member, MemberObject)
        assert compact_member.id == 42
        assert not hasattr(compact_member, "memberId")
        assert "memberId" not in compact_member.__dict__

        class ObjectDetailSchema(Schema):
            member = fields.Nested(ObjectMemberSchema)

        detail_member = ObjectDetailSchema().load(
            {"member": {"memberId": "42", "displayName": "Ada"}}
        )["member"]
        assert isinstance(detail_member, MemberObject)
        assert detail_member.id == 42
        assert detail_member.name == "Ada"
        assert not hasattr(detail_member, "memberId")
        assert not hasattr(detail_member, "displayName")
        assert set(detail_member.__dict__) == {"id", "name"}


class TestExistingSchemaInstanceIndependentBinding:
    """The same already-instantiated Schema may be passed to both views (and to
    several Pluck fields). Each field resolves its own projected copy; the
    original instance's options and bindings must remain independent."""

    def test_shared_instance_serves_detail_and_compact(self):
        shared = MemberSchema()

        class DetailFromInstanceSchema(Schema):
            member = fields.Nested(shared)

        class CompactFromInstanceSchema(Schema):
            member_id = fields.Pluck(shared, "member_id")

        detail_schema = DetailFromInstanceSchema()
        compact_schema = CompactFromInstanceSchema()

        assert compact_schema.load({"member_id": "42"}) == {"member_id": {"id": 42}}
        assert detail_schema.load(
            {"member": {"memberId": "42", "displayName": "Ada"}}
        ) == {"member": {"id": 42, "name": "Ada"}}

        assert compact_schema.dump({"member_id": {"id": 42}}) == {"member_id": 42}
        assert detail_schema.dump({"member": {"id": 42, "name": "Ada"}}) == {
            "member": {"memberId": 42, "displayName": "Ada"}
        }

        # The shared instance was not given the Pluck projection.
        assert shared.only is None
        assert set(shared.fields) == {"member_id", "display_name", "nickname"}
        assert shared.load({"memberId": "1", "displayName": "Zed"}) == {
            "id": 1,
            "name": "Zed",
        }

    def test_two_plucks_over_one_instance_keep_distinct_projections(self):
        shared = MemberSchema()

        class TwoProjectionsSchema(Schema):
            id_ref = fields.Pluck(shared, "member_id")
            name_ref = fields.Pluck(shared, "display_name")

        schema = TwoProjectionsSchema()
        assert schema.load({"id_ref": "42", "name_ref": "Ada"}) == {
            "id_ref": {"id": 42},
            "name_ref": {"name": "Ada"},
        }

        id_pluck = schema.fields["id_ref"]
        name_pluck = schema.fields["name_ref"]

        assert id_pluck.schema is not shared
        assert name_pluck.schema is not shared
        assert id_pluck.schema.only == {"member_id"}
        assert list(id_pluck.schema.fields) == ["member_id"]
        assert name_pluck.schema.only == {"display_name"}
        assert list(name_pluck.schema.fields) == ["display_name"]
        assert id_pluck._field_data_key == "memberId"
        assert name_pluck._field_data_key == "displayName"

        # Repeated, interleaved direct use cannot cross-bind the projections.
        assert id_pluck.deserialize("7", "id_ref", {"id_ref": "7"}) == {"id": 7}
        assert name_pluck.deserialize("Grace", "name_ref", {"name_ref": "Grace"}) == {
            "name": "Grace"
        }
        assert id_pluck.deserialize("8", "id_ref", {"id_ref": "8"}) == {"id": 8}

        # The original instance still exposes and validates every field.
        assert shared.only is None
        assert set(shared.fields) == {"member_id", "display_name", "nickname"}
        assert shared.load({"memberId": 9, "displayName": "Z"}) == {
            "id": 9,
            "name": "Z",
        }

    def test_instance_collection_via_list_composition_keeps_attribution(self):
        shared = MemberSchema()

        class CompactListFromInstanceSchema(Schema):
            member_ids = fields.List(fields.Pluck(shared, "member_id"))

        schema = CompactListFromInstanceSchema()

        assert schema.load({"member_ids": ["1", 2, 3]}) == {
            "member_ids": [{"id": 1}, {"id": 2}, {"id": 3}]
        }

        with pytest.raises(ValidationError) as exc_info:
            schema.load({"member_ids": BAD_COMPACT_IDS})

        assert exc_info.value.messages == {"member_ids": SHARED_FIELD_ERRORS}
        assert exc_info.value.valid_data == {"member_ids": SHARED_FIELD_PARTIAL_DATA}
