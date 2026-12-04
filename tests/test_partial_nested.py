"""Tests for request-level ``partial`` and nested schema defaults.

Documented semantics under test:

* A nested schema configured with ``partial`` accepts its missing fields unless
  the request says otherwise. ``partial=None`` inherits that configuration and
  ``partial=True`` relaxes every branch.
* Any other request-level value (a collection of names or ``False``) decides
  the missing-field policy for that request instead of merging with the
  configured nested defaults. Dot-delimited entries target nested fields.
* Listing a parent name only makes the parent optional. A parent that is
  submitted still validates its child, and provided values are always
  validated against field constraints.
* Relaxation applies to the current request only: it must not change later
  requests, sibling branches, or other schema instances.
"""

import copy

import pytest

from marshmallow import Schema, ValidationError, fields, validate

MISSING = ["Missing data for required field."]


def make_bundle_schemas():
    """Create a schema tree with two branches sharing a nested default.

    ``primary`` and ``secondary`` are bound to the same nested schema instance,
    which relaxes ``rank``. ``strict`` has no nested default.
    """

    class LeafSchema(Schema):
        code = fields.String(required=True, validate=validate.Length(equal=3))
        rank = fields.Integer(required=True, validate=validate.Range(min=0, max=9))

    leaf_default = LeafSchema(partial=("rank",))

    class BundleSchema(Schema):
        label = fields.String(required=True)
        primary = fields.Nested(leaf_default, required=True)
        secondary = fields.Nested(leaf_default)
        strict = fields.Nested(LeafSchema)

    return LeafSchema, BundleSchema


def bundle_payload(*, primary=None, secondary=None, strict=None, label="bundle"):
    return {
        "label": label,
        "primary": {"code": "ABC"} if primary is None else primary,
        "secondary": {"code": "DEF"} if secondary is None else secondary,
        "strict": {"code": "GHI", "rank": 3} if strict is None else strict,
    }


def load_outcome(schema, data, **kwargs):
    """Return either loaded data or the raised ``ValidationError``."""
    try:
        return schema.load(copy.deepcopy(data), **kwargs)
    except ValidationError as error:
        return error


def assert_equal_single_and_many_results(single, many):
    """Assert that a ``many=True`` call applied the same request policy."""
    if isinstance(single, ValidationError):
        assert isinstance(many, ValidationError)
        assert many.messages == {0: single.messages, 1: single.messages}
        assert many.valid_data == [single.valid_data, single.valid_data]
    else:
        assert isinstance(many, list)
        assert many == [single, single]


class TestNestedPartialPrecedence:
    def test_full_request_inherits_nested_schema_default(self):
        _, BundleSchema = make_bundle_schemas()
        loaded = BundleSchema().load(bundle_payload())
        assert loaded == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_explicit_none_inherits_nested_schema_default(self):
        _, BundleSchema = make_bundle_schemas()
        assert BundleSchema().load(bundle_payload(), partial=None) == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_nested_default_applies_only_to_the_branch_that_declares_it(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(strict={"code": "GHI"}))
        assert excinfo.value.messages == {"strict": {"rank": MISSING}}
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI"},
        }

    @pytest.mark.parametrize("request_partial", [(), False])
    def test_explicit_request_partial_replaces_nested_default(self, request_partial):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(), partial=request_partial)
        assert excinfo.value.messages == {
            "primary": {"rank": MISSING},
            "secondary": {"rank": MISSING},
        }
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_listed_parent_field_also_replaces_nested_default(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(), partial=("label",))
        assert excinfo.value.messages == {
            "primary": {"rank": MISSING},
            "secondary": {"rank": MISSING},
        }

    def test_path_list_replaces_default_instead_of_merging_with_it(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(), partial=("primary.rank",))
        assert excinfo.value.messages == {"secondary": {"rank": MISSING}}
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_path_relaxes_only_the_named_missing_field(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(), partial=("primary.code",))
        assert excinfo.value.messages == {
            "primary": {"rank": MISSING},
            "secondary": {"rank": MISSING},
        }

    @pytest.mark.parametrize(
        "paths",
        [
            ("primary.rank", "secondary.rank"),
            ["primary.rank", "secondary.rank"],
            {"primary.rank", "secondary.rank"},
        ],
    )
    def test_path_collections_are_equivalent(self, paths):
        _, BundleSchema = make_bundle_schemas()
        assert BundleSchema().load(bundle_payload(), partial=paths) == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_paths_do_not_relax_a_branch_without_a_nested_default(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(
                bundle_payload(strict={"code": "GHI"}),
                partial=("primary.rank", "secondary.rank"),
            )
        assert excinfo.value.messages == {"strict": {"rank": MISSING}}

    def test_request_partial_true_relaxes_every_branch(self):
        _, BundleSchema = make_bundle_schemas()
        data = {"label": "bundle", "primary": {}, "secondary": {}, "strict": {}}
        assert BundleSchema().load(data, partial=True) == data


class TestProvidedValuesUnderPartial:
    def test_provided_value_is_validated_when_its_path_is_relaxed(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(
                bundle_payload(
                    primary={"code": "ABC", "rank": -1},
                    secondary={"code": "DEF", "rank": 2},
                ),
                partial=("primary.rank",),
            )
        assert excinfo.value.messages == {
            "primary": {
                "rank": [
                    "Must be greater than or equal to 0 and less than or equal to 9."
                ]
            }
        }
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF", "rank": 2},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_provided_value_is_validated_under_partial_true(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(
                {
                    "label": "bundle",
                    "primary": {"code": "AB", "rank": 1},
                    "secondary": {},
                    "strict": {"code": "GHI", "rank": -1},
                },
                partial=True,
            )
        assert excinfo.value.messages == {
            "primary": {"code": ["Length must be 3."]},
            "strict": {
                "rank": [
                    "Must be greater than or equal to 0 and less than or equal to 9."
                ]
            },
        }
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"rank": 1},
            "secondary": {},
            "strict": {"code": "GHI"},
        }

    def test_nested_default_skips_presence_but_not_field_constraints(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(primary={"code": "AB"}))
        assert excinfo.value.messages == {"primary": {"code": ["Length must be 3."]}}
        # Nothing usable was loaded for the failed branch, so it is absent
        # from valid_data while the other branches remain available.
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_relaxing_one_branch_does_not_weaken_another_branch(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(
                bundle_payload(
                    primary={"code": "ABC"},
                    secondary={"code": "DEF", "rank": -1},
                ),
                partial=("primary.rank",),
            )
        assert excinfo.value.messages == {
            "secondary": {
                "rank": [
                    "Must be greater than or equal to 0 and less than or equal to 9."
                ]
            }
        }
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }


class TestParentAbsenceVersusSubmittedChild:
    # A collection request replaces nested defaults, so these cases supply
    # ``secondary.rank`` explicitly and only exercise the parent of interest.

    def test_listed_parent_may_be_absent(self):
        _, BundleSchema = make_bundle_schemas()
        data = bundle_payload(secondary={"code": "DEF", "rank": 2})
        del data["primary"]
        assert BundleSchema().load(data, partial=("primary",)) == {
            "label": "bundle",
            "secondary": {"code": "DEF", "rank": 2},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_unlisted_parent_is_still_required(self):
        _, BundleSchema = make_bundle_schemas()
        data = bundle_payload()
        del data["primary"]
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(data)
        assert excinfo.value.messages == {"primary": MISSING}

    def test_submitted_parent_is_validated_even_when_the_parent_is_listed(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(
                bundle_payload(primary={}, secondary={"code": "DEF", "rank": 2}),
                partial=("primary",),
            )
        assert excinfo.value.messages == {
            "primary": {"code": MISSING, "rank": MISSING},
        }
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "secondary": {"code": "DEF", "rank": 2},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_listing_the_parent_does_not_list_its_child_fields(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(), partial=("primary",))
        assert excinfo.value.messages == {
            "primary": {"rank": MISSING},
            "secondary": {"rank": MISSING},
        }

    def test_child_path_does_not_make_the_parent_optional(self):
        _, BundleSchema = make_bundle_schemas()
        data = bundle_payload(secondary={"code": "DEF", "rank": 2})
        del data["primary"]
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(data, partial=("primary.rank",))
        assert excinfo.value.messages == {"primary": MISSING}

    def test_parent_and_child_paths_can_be_combined(self):
        _, BundleSchema = make_bundle_schemas()
        data = bundle_payload(secondary={"code": "DEF", "rank": 2})
        del data["primary"]
        assert BundleSchema().load(data, partial=("primary", "primary.rank")) == {
            "label": "bundle",
            "secondary": {"code": "DEF", "rank": 2},
            "strict": {"code": "GHI", "rank": 3},
        }


class TestRequestIsolation:
    def test_relaxing_request_does_not_change_the_next_request(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        default_payload = bundle_payload()

        first = schema.load(copy.deepcopy(default_payload))
        assert first["primary"] == {"code": "ABC"}

        with pytest.raises(ValidationError) as excinfo:
            schema.load(copy.deepcopy(default_payload), partial=())
        assert excinfo.value.messages == {
            "primary": {"rank": MISSING},
            "secondary": {"rank": MISSING},
        }

        again = schema.load(copy.deepcopy(default_payload))
        assert again == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_relaxed_path_does_not_leak_into_a_later_full_request(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        schema.load(bundle_payload(), partial=("primary.rank", "secondary.rank"))

        with pytest.raises(ValidationError) as excinfo:
            schema.load(bundle_payload(strict={"code": "GHI"}))
        assert excinfo.value.messages == {"strict": {"rank": MISSING}}

    def test_relaxing_one_branch_does_not_change_the_sibling_branch(self):
        _, BundleSchema = make_bundle_schemas()
        with pytest.raises(ValidationError) as excinfo:
            BundleSchema().load(bundle_payload(), partial=("primary.rank",))
        assert excinfo.value.messages == {"secondary": {"rank": MISSING}}

    def test_nested_default_shared_by_branches_is_not_mutated(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        nested_field = schema.fields["primary"]
        assert nested_field.schema.partial == ("rank",)

        schema.load(bundle_payload(), partial=("primary.rank", "secondary.rank"))
        assert nested_field.schema.partial == ("rank",)

        assert schema.load(bundle_payload())["secondary"] == {"code": "DEF"}

    def test_schema_instances_sharing_a_nested_schema_are_isolated(self):
        _, BundleSchema = make_bundle_schemas()
        first = BundleSchema()
        second = BundleSchema()

        assert first.load(bundle_payload())["primary"] == {"code": "ABC"}

        with pytest.raises(ValidationError) as excinfo:
            second.load(bundle_payload(), partial=())
        assert excinfo.value.messages == {
            "primary": {"rank": MISSING},
            "secondary": {"rank": MISSING},
        }

        assert first.load(bundle_payload())["primary"] == {"code": "ABC"}
        assert second.load(bundle_payload())["primary"] == {"code": "ABC"}

    def test_validate_does_not_change_the_next_load(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        assert schema.validate(copy.deepcopy(bundle_payload())) == {}

        schema.validate(copy.deepcopy(bundle_payload()), partial=True)

        assert schema.load(bundle_payload()) == {
            "label": "bundle",
            "primary": {"code": "ABC"},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }


class TestSchemaInstancePartialAsDefault:
    def test_instance_partial_true_is_inherited_by_nested_branches(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema(partial=True)
        data = {"label": "bundle", "primary": {}, "secondary": {}, "strict": {}}
        assert schema.load(data) == data

    def test_instance_partial_collection_replaces_nested_default(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema(partial=("label",))
        with pytest.raises(ValidationError) as excinfo:
            schema.load(
                bundle_payload(primary={"code": "ABC", "rank": 1}),
            )
        assert excinfo.value.messages == {"secondary": {"rank": MISSING}}
        assert excinfo.value.valid_data == {
            "label": "bundle",
            "primary": {"code": "ABC", "rank": 1},
            "secondary": {"code": "DEF"},
            "strict": {"code": "GHI", "rank": 3},
        }

    def test_instance_partial_makes_its_own_field_optional(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema(partial=("label",))
        data = bundle_payload()
        del data["label"]
        with pytest.raises(ValidationError) as excinfo:
            schema.load(data)
        # ``label`` is allowed to be missing, but the nested defaults are
        # still replaced and each branch must supply ``rank``.
        assert "label" not in excinfo.value.messages

    def test_request_partial_overrides_instance_partial(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema(partial=True)
        with pytest.raises(ValidationError) as excinfo:
            schema.load(
                bundle_payload(primary={"code": "ABC", "rank": 1}),
                partial=(),
            )
        assert excinfo.value.messages == {"secondary": {"rank": MISSING}}

    def test_nested_schema_instance_partial_is_inherited(self):
        _, BundleSchema = make_bundle_schemas()
        nested_schema = BundleSchema(partial=True)

        class HolderSchema(Schema):
            bundle = fields.Nested(nested_schema)

        data = {
            "bundle": {"label": "bundle", "primary": {}, "secondary": {}, "strict": {}}
        }
        assert HolderSchema().load(data) == data

    def test_request_partial_overrides_nested_schema_instance_partial(self):
        _, BundleSchema = make_bundle_schemas()
        nested_schema = BundleSchema(partial=True)

        class HolderSchema(Schema):
            bundle = fields.Nested(nested_schema)

        data = bundle_payload(
            primary={"code": "ABC", "rank": 1},
            secondary={"code": "DEF", "rank": 2},
            strict={"code": "GHI"},
        )
        with pytest.raises(ValidationError) as excinfo:
            HolderSchema().load({"bundle": data}, partial=())
        assert excinfo.value.messages == {"bundle": {"strict": {"rank": MISSING}}}


class TestBatchAndSingleEntryParity:
    @pytest.mark.parametrize(
        "request_partial",
        [None, True, (), False, ("primary.rank",), ("primary.rank", "secondary.rank")],
    )
    def test_load_many_applies_the_same_request_policy(self, request_partial):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        single = load_outcome(schema, bundle_payload(), partial=request_partial)
        many = load_outcome(
            schema,
            [bundle_payload(), bundle_payload()],
            many=True,
            partial=request_partial,
        )
        assert_equal_single_and_many_results(single, many)

    @pytest.mark.parametrize(
        "request_partial",
        [None, True, (), False, ("primary.rank",), ("primary.rank", "secondary.rank")],
    )
    def test_validate_many_applies_the_same_request_policy(self, request_partial):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        single_errors = schema.validate(
            copy.deepcopy(bundle_payload()), partial=request_partial
        )
        many_errors = schema.validate(
            [bundle_payload(), bundle_payload()], many=True, partial=request_partial
        )
        if single_errors:
            assert many_errors == {0: single_errors, 1: single_errors}
        else:
            assert many_errors == {}

    def test_batch_errors_are_localized_to_the_failing_item(self):
        _, BundleSchema = make_bundle_schemas()
        schema = BundleSchema()
        complete = bundle_payload(secondary={"code": "DEF", "rank": 1})
        incomplete = bundle_payload(secondary={"code": "DEF"})
        result = load_outcome(
            schema,
            [complete, incomplete],
            many=True,
            partial=("primary.rank",),
        )

        assert isinstance(result, ValidationError)
        assert result.messages == {1: {"secondary": {"rank": MISSING}}}
        assert result.valid_data == [
            {
                "label": "bundle",
                "primary": {"code": "ABC"},
                "secondary": {"code": "DEF", "rank": 1},
                "strict": {"code": "GHI", "rank": 3},
            },
            {
                "label": "bundle",
                "primary": {"code": "ABC"},
                "secondary": {"code": "DEF"},
                "strict": {"code": "GHI", "rank": 3},
            },
        ]


class TestNestedManyField:
    def test_nested_many_inherits_default_then_obeys_request_override(self):
        class LeafSchema(Schema):
            code = fields.String(required=True)
            rank = fields.Integer(required=True)

        class ReaderSchema(Schema):
            leaves = fields.Nested(LeafSchema(partial=("rank",), many=True))

        schema = ReaderSchema()
        payload = {"leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]}

        assert schema.load(copy.deepcopy(payload)) == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

        with pytest.raises(ValidationError) as excinfo:
            schema.load(copy.deepcopy(payload), partial=())
        assert excinfo.value.messages == {"leaves": {0: {"rank": MISSING}}}
        assert excinfo.value.valid_data == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

        assert schema.load(copy.deepcopy(payload), partial=("leaves.rank",)) == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

        assert schema.load(copy.deepcopy(payload)) == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

    def test_nested_many_provided_values_are_still_validated(self):
        class LeafSchema(Schema):
            code = fields.String(required=True, validate=validate.Length(equal=3))
            rank = fields.Integer(required=True, validate=validate.Range(min=0))

        class ReaderSchema(Schema):
            leaves = fields.Nested(LeafSchema(partial=("rank",), many=True))

        with pytest.raises(ValidationError) as excinfo:
            ReaderSchema().load(
                {"leaves": [{"code": "ABC"}, {"code": "DEF", "rank": -1}]}
            )
        assert excinfo.value.messages == {
            "leaves": {
                1: {"rank": ["Must be greater than or equal to 0."]},
            }
        }
        assert excinfo.value.valid_data == {
            "leaves": [{"code": "ABC"}, {"code": "DEF"}]
        }


class TestListAndDictPropagation:
    def test_list_of_nested_inherits_and_overrides_default(self):
        class LeafSchema(Schema):
            code = fields.String(required=True)
            rank = fields.Integer(required=True)

        class HolderSchema(Schema):
            leaves = fields.List(fields.Nested(LeafSchema(partial=("rank",))))

        schema = HolderSchema()
        payload = {"leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]}

        assert schema.load(copy.deepcopy(payload)) == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

        with pytest.raises(ValidationError) as excinfo:
            schema.load(copy.deepcopy(payload), partial=())
        assert excinfo.value.messages == {"leaves": {0: {"rank": MISSING}}}
        assert excinfo.value.valid_data == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

        assert schema.load(copy.deepcopy(payload), partial=("leaves.rank",)) == {
            "leaves": [{"code": "ABC"}, {"code": "DEF", "rank": 2}]
        }

    def test_dict_of_nested_inherits_and_overrides_default(self):
        class LeafSchema(Schema):
            code = fields.String(required=True)
            rank = fields.Integer(required=True)

        class HolderSchema(Schema):
            mapping = fields.Dict(values=fields.Nested(LeafSchema(partial=("rank",))))

        schema = HolderSchema()
        payload = {"mapping": {"first": {"code": "ABC"}}}

        assert schema.load(copy.deepcopy(payload)) == {
            "mapping": {"first": {"code": "ABC"}}
        }

        with pytest.raises(ValidationError) as excinfo:
            schema.load(copy.deepcopy(payload), partial=())
        assert excinfo.value.messages == {
            "mapping": {"first": {"value": {"rank": MISSING}}}
        }

        assert schema.load(copy.deepcopy(payload), partial=("mapping.rank",)) == {
            "mapping": {"first": {"code": "ABC"}}
        }
