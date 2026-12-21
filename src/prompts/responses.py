"""JSON decoding for model proposals whose fields can affect persisted data."""

from json import JSONDecoder


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate field in model output")
    return fields


def _invalid_constant(value):
    raise ValueError("Non-finite number in model output")


def proposal_decoder() -> JSONDecoder:
    """Reject ambiguous fields at every nesting level before schema validation."""
    return JSONDecoder(object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
