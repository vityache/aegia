"""Strict safe YAML data with exact decimal scalars and unique string keys."""

from decimal import Decimal, InvalidOperation

from ruamel.yaml import YAML
from ruamel.yaml.constructor import SafeConstructor
from ruamel.yaml.error import YAMLError


class DataError(ValueError):
    """YAML cannot be interpreted unambiguously; never includes source text."""


class _Constructor(SafeConstructor):
    pass


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result:
            raise DataError("mapping keys must be unique strings")
        result[key] = loader.construct_object(value_node)
    return result


def _decimal(loader, node):
    try:
        return Decimal(loader.construct_scalar(node).replace("_", ""))
    except InvalidOperation:
        raise DataError("invalid decimal") from None


_Constructor.add_constructor("tag:yaml.org,2002:map", _mapping)
_Constructor.add_constructor("tag:yaml.org,2002:float", _decimal)


def loads(text: str):
    try:
        parser = YAML(typ="safe", pure=True)
        parser.Constructor = _Constructor
        return parser.load(text)
    except (YAMLError, ValueError, RecursionError):
        raise DataError("YAML data could not be read unambiguously") from None
