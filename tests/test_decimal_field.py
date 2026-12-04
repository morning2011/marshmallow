"""Tests for the precision, rounding, string-output and special-value
contract of `marshmallow.fields.Decimal`.

These tests pin *Decimal semantics*: every input type (``str``, ``int``,
``float``, ``decimal.Decimal``) is converted through its string form, so
results must never depend on the binary floating-point approximation of
the input, and positive/negative midpoints must round symmetrically
regardless of the conversion path taken.
"""

import decimal

import pytest

from marshmallow import ValidationError, fields


class Obj:
    """Simple attribute holder for serialization tests."""

    def __init__(self, value):
        self.value = value


def dump(field, value):
    return field.serialize("value", Obj(value))


class TestDecimalLoadPrecision:
    """`load` must quantize to `places` using the configured rounding,
    and must not quantize at all when `places` is None."""

    def test_no_places_preserves_full_precision(self):
        field = fields.Decimal()
        result = field.deserialize("0.123456789012345678901234567890")
        assert result == decimal.Decimal("0.123456789012345678901234567890")
        # exponent form is preserved as-is without quantization
        assert field.deserialize("1E+2") == decimal.Decimal("1E+2")

    def test_places_quantizes_exactly(self):
        field = fields.Decimal(2)
        assert field.deserialize("12.355") == decimal.Decimal("12.36")
        # result exponent matches `places` exactly
        assert field.deserialize("12.355").as_tuple() == (0, (1, 2, 3, 6), -2)
        assert field.deserialize("1") == decimal.Decimal("1.00")

    def test_places_zero_quantizes_to_integer_value(self):
        field = fields.Decimal(0)
        assert field.deserialize("12.5") == decimal.Decimal("12")
        assert isinstance(field.deserialize("12.5"), decimal.Decimal)

    @pytest.mark.parametrize(
        ("rounding", "expected_pos", "expected_neg"),
        [
            # default context rounding (ROUND_HALF_EVEN): ties to even
            (None, "2", "-2"),
            # ROUND_HALF_UP: ties away from zero, symmetric in sign
            (decimal.ROUND_HALF_UP, "3", "-3"),
            # ROUND_DOWN: toward zero
            (decimal.ROUND_DOWN, "2", "-2"),
            # ROUND_UP: away from zero
            (decimal.ROUND_UP, "3", "-3"),
            # ROUND_FLOOR / ROUND_CEILING: asymmetric by design
            (decimal.ROUND_FLOOR, "2", "-3"),
            (decimal.ROUND_CEILING, "3", "-2"),
        ],
    )
    def test_midpoint_rounding_is_sign_symmetric(
        self, rounding, expected_pos, expected_neg
    ):
        field = fields.Decimal(0, rounding)
        assert field.deserialize("2.5") == decimal.Decimal(expected_pos)
        assert field.deserialize("-2.5") == decimal.Decimal(expected_neg)

    def test_half_even_rounding_at_midpoints(self):
        # explicit midpoint boundaries under the default context rounding
        field = fields.Decimal(0)
        assert field.deserialize("2.5") == decimal.Decimal("2")
        assert field.deserialize("3.5") == decimal.Decimal("4")
        assert field.deserialize("-2.5") == decimal.Decimal("-2")
        assert field.deserialize("-3.5") == decimal.Decimal("-4")

    def test_half_up_midpoint_boundaries(self):
        field = fields.Decimal(2, decimal.ROUND_HALF_UP)
        assert field.deserialize("0.145") == decimal.Decimal("0.15")
        assert field.deserialize("-0.145") == decimal.Decimal("-0.15")
        # just below / just above the midpoint
        assert field.deserialize("0.1449") == decimal.Decimal("0.14")
        assert field.deserialize("0.1451") == decimal.Decimal("0.15")
        assert field.deserialize("-0.1449") == decimal.Decimal("-0.14")
        assert field.deserialize("-0.1451") == decimal.Decimal("-0.15")

    def test_invalid_input_raises(self):
        field = fields.Decimal(2)
        for invalid in ("abc", [1, 2], {}, True, False):
            with pytest.raises(ValidationError) as excinfo:
                field.deserialize(invalid)
            assert excinfo.value.args[0] == "Not a valid number."


class TestDecimalDumpPrecision:
    """`dump` must apply the same quantize/rounding rules as `load`."""

    def test_no_places_preserves_full_precision(self):
        field = fields.Decimal()
        result = dump(field, decimal.Decimal("0.123456789012345678901234567890"))
        assert result == decimal.Decimal("0.123456789012345678901234567890")
        assert isinstance(result, decimal.Decimal)

    def test_places_and_rounding(self):
        field = fields.Decimal(1, decimal.ROUND_DOWN)
        assert dump(field, "12.355") == decimal.Decimal("12.3")
        assert dump(field, "-12.355") == decimal.Decimal("-12.3")

    def test_midpoint_rounding_matches_load(self):
        field = fields.Decimal(0, decimal.ROUND_HALF_UP)
        assert dump(field, "2.5") == decimal.Decimal("3")
        assert dump(field, "-2.5") == decimal.Decimal("-3")

    def test_none_passes_through(self):
        field = fields.Decimal(2, as_string=True)
        assert dump(field, None) is None


class TestDecimalConversionPathConsistency:
    """float, str, int and Decimal inputs must all produce identical
    results: the field converts via ``str(value)`` so binary float
    approximations must never leak into the decimal result."""

    @pytest.mark.parametrize(
        ("places", "expected_tuple"),
        [(None, (0, (1,), -1)), (2, (0, (1, 0), -2))],
    )
    def test_input_types_agree(self, places, expected_tuple):
        field = fields.Decimal(places)
        from_float = field.deserialize(0.1)
        from_str = field.deserialize("0.1")
        from_decimal = field.deserialize(decimal.Decimal("0.1"))
        assert from_float == from_str == from_decimal
        assert from_float.as_tuple() == from_str.as_tuple() == expected_tuple

    def test_float_input_does_not_use_binary_approximation(self):
        field = fields.Decimal()
        # Decimal(0.1) from a binary float would be
        # 0.1000000000000000055511151231257827021181583404541015625
        assert field.deserialize(0.1) == decimal.Decimal("0.1")
        assert field.deserialize(0.1).as_tuple() == (0, (1,), -1)

    def test_float_midpoint_rounds_like_decimal_literal(self):
        # 2.675 is not exactly representable in binary; the field must
        # still round the *decimal* value 2.675, not its binary expansion
        field = fields.Decimal(2, decimal.ROUND_HALF_UP)
        assert field.deserialize(2.675) == decimal.Decimal("2.68")
        assert field.deserialize(2.675) == field.deserialize("2.675")
        assert field.deserialize(-2.675) == decimal.Decimal("-2.68")
        assert field.deserialize(-2.675) == field.deserialize("-2.675")

    def test_float_and_string_midpoints_agree_in_both_directions(self):
        field = fields.Decimal(2, decimal.ROUND_HALF_UP)
        for midpoint in ("0.145", "-0.145"):
            as_float = float(midpoint)
            assert field.deserialize(as_float) == field.deserialize(midpoint)

    def test_decimal_arithmetic_semantics_preserved(self):
        field = fields.Decimal()
        # classic binary-float trap: 0.1 + 0.2 != 0.3 in float,
        # but must hold exactly after decimal deserialization
        total = field.deserialize("0.1") + field.deserialize("0.2")
        assert total == decimal.Decimal("0.3")
        assert total == field.deserialize("0.3")

    def test_dump_and_load_paths_agree_for_float_input(self):
        field = fields.Decimal(2, decimal.ROUND_HALF_UP)
        assert dump(field, 0.145) == field.deserialize(0.145) == decimal.Decimal(
            "0.15"
        )

    def test_int_input(self):
        field = fields.Decimal()
        assert field.deserialize(12) == decimal.Decimal(12)
        assert isinstance(field.deserialize(12), decimal.Decimal)


class TestDecimalAsString:
    """`as_string=True` must render with ``format(value, "f")``:
    fixed-point notation, never scientific notation."""

    def test_dump_returns_str(self):
        field = fields.Decimal(as_string=True)
        result = dump(field, "12.355")
        assert isinstance(result, str)
        assert result == "12.355"

    def test_no_scientific_notation(self):
        field = fields.Decimal(as_string=True)
        assert dump(field, decimal.Decimal("1E+2")) == "100"
        assert dump(field, decimal.Decimal("1E-7")) == "0.0000001"
        assert dump(field, decimal.Decimal("-1.23E+5")) == "-123000"

    def test_quantized_output_keeps_trailing_zeros(self):
        field = fields.Decimal(2, as_string=True)
        assert dump(field, "12") == "12.00"
        assert dump(field, "12.355") == "12.36"
        field = fields.Decimal(0, as_string=True)
        assert dump(field, "12.5") == "12"

    def test_load_still_returns_decimal_when_as_string(self):
        # as_string only affects serialization
        field = fields.Decimal(as_string=True)
        result = field.deserialize("12.355")
        assert isinstance(result, decimal.Decimal)
        assert result == decimal.Decimal("12.355")

    def test_special_values_render_as_strings(self):
        field = fields.Decimal(as_string=True, allow_nan=True)
        assert dump(field, decimal.Decimal("NaN")) == "NaN"
        assert dump(field, decimal.Decimal("Infinity")) == "Infinity"
        assert dump(field, decimal.Decimal("-Infinity")) == "-Infinity"


class TestDecimalSpecialValues:
    """`allow_nan` gates NaN/Infinity on load; when allowed, NaN variants
    are normalized and infinities are never quantized."""

    @pytest.mark.parametrize("value", ["NaN", "-NaN", "sNaN", "Infinity", "-Infinity"])
    def test_special_values_rejected_by_default(self, value):
        field = fields.Decimal()
        with pytest.raises(ValidationError) as excinfo:
            field.deserialize(value)
        assert (
            excinfo.value.args[0]
            == "Special numeric values (nan or infinity) are not permitted."
        )

    @pytest.mark.parametrize("value", ["NaN", "-NaN", "sNaN", "-sNaN"])
    def test_nan_normalized_to_quiet_positive_nan(self, value):
        field = fields.Decimal(allow_nan=True)
        result = field.deserialize(value)
        assert isinstance(result, decimal.Decimal)
        assert result.is_qnan()
        assert not result.is_signed()

    def test_infinities_allowed_and_not_quantized(self):
        field = fields.Decimal(places=2, allow_nan=True)
        pos = field.deserialize("Infinity")
        neg = field.deserialize("-Infinity")
        assert pos.is_infinite() and not pos.is_signed()
        assert neg.is_infinite() and neg.is_signed()

    def test_nan_not_quantized(self):
        field = fields.Decimal(places=2, allow_nan=True)
        assert field.deserialize("NaN").is_qnan()

    def test_special_values_round_trip(self):
        field = fields.Decimal(allow_nan=True)
        for value in ("NaN", "Infinity", "-Infinity"):
            loaded = field.deserialize(value)
            dumped = dump(field, loaded)
            if loaded.is_nan():
                assert dumped.is_qnan()
            else:
                assert dumped == loaded

    def test_dump_normalizes_nan_variants(self):
        field = fields.Decimal(allow_nan=True)
        for value in ("NaN", "-NaN", "sNaN", "-sNaN"):
            result = dump(field, decimal.Decimal(value))
            assert result.is_qnan()
            assert not result.is_signed()

    def test_signed_zero_preserved(self):
        field = fields.Decimal()
        result = field.deserialize("-0")
        assert result == decimal.Decimal(0)
        assert result.is_signed()
