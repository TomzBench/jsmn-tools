"""The relative $refs of one spec.

A relative ref (``./file`` or ``../file``, with or without a fragment)
names a file by where the spec that wrote it is, which the tree does not
know. Both passes here are pure: they rebuild the tree and leave what a
ref means, and any reading, to the function they are given.
"""

from collections.abc import Callable
from typing import Any

from jsmn_tools.node import Behavior, Node, Ref


def rebase_refs(
    obj: Any,
    context: tuple[Node, Behavior],
    rebase: Callable[[str], str],
) -> Any:
    """Rebuild *obj* with every relative ``$ref`` passed through *rebase*.

    Only a ref the draft reads as a reference is offered. One in data
    (``example``, ``default``, ``x-*``, an operation's ``description``) is
    left as written.
    """
    (node, _) = context
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for key, val in obj.items():
            if key != "$ref":
                out[key] = rebase_refs(val, node.child(key), rebase)
            elif _relative(val) and not node.opaque:
                out[key] = rebase(val)
            else:
                out[key] = val
        return out
    if isinstance(obj, list):
        return [rebase_refs(item, context, rebase) for item in obj]
    return obj


def inline_refs(obj: Any, read: Callable[[str], Any]) -> Any:
    """Rebuild *obj* with every whole-file ref replaced by ``read(ref)``.

    A whole-file ref is a relative ``$ref`` with no fragment. The object
    that holds it is replaced wherever it is written, in a schema or in
    data, and what *read* returns is not looked into.
    """
    if isinstance(obj, dict):
        raw = obj.get("$ref")
        if _relative(raw) and "#" not in raw:
            return read(raw)
        return {key: inline_refs(val, read) for key, val in obj.items()}
    if isinstance(obj, list):
        return [inline_refs(item, read) for item in obj]
    return obj


def _relative(raw: Any) -> bool:
    return isinstance(raw, str) and Ref(raw).is_relative
