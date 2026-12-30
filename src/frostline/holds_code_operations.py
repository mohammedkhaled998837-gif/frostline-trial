"""Bound place/list/check operations naming the register code.

Split out of :mod:`frostline.holds_operations`, which re-exports
the names here, so callers may import them from either module.
The place, list, and check cores live in ``holds_service`` and
are passed in by the register modules that bind them, so this
module imports nothing from either at runtime and the split
stays acyclic.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from inspect import Parameter, Signature
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from frostline.holds_operations import HoldRegister

Connection = sqlite3.Connection


class PlaceHold(Protocol):
    """Place a hold on one code; a second active hold conflicts.

    The code parameter carries the register's own name
    (``door_code``, ``site_code``, ...) at runtime; the
    protocol spells it ``code`` once for typing.
    """

    def __call__(
        self,
        conn: Connection,
        code: str,
        reason: str,
        *,
        category: str = ...,
        severity: str = "major",
        note: str | None = None,
        review_by: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]: ...


class ListHolds(Protocol):
    """Holds newest first, filtered; filters judged before stored rows."""

    def __call__(
        self,
        conn: Connection,
        *,
        code: str | None = None,
        status: str | None = None,
        category: str | None = None,
        severity: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...


class CheckHold(Protocol):
    """Is the code under a hold right now, and under which hold?"""

    def __call__(self, conn: Connection, code: str) -> dict[str, Any]: ...


class PlaceCore(Protocol):
    """The shared place core, as ``holds_service.place_hold`` spells it."""

    def __call__(
        self,
        spec: HoldRegister,
        conn: Connection,
        code: str,
        reason: str,
        *,
        category: str,
        severity: str = "major",
        note: str | None = None,
        review_by: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]: ...


class ListCore(Protocol):
    """The shared list core, as ``holds_service.list_holds`` spells it."""

    def __call__(
        self,
        spec: HoldRegister,
        conn: Connection,
        *,
        code: str | None = None,
        status: str | None = None,
        category: str | None = None,
        severity: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...


class CheckCore(Protocol):
    """The shared check core, as ``holds_service.check_hold`` spells it."""

    def __call__(self, spec: HoldRegister, conn: Connection, code: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class HoldCodeOperations:
    """The spec-bound operations whose signatures name the register code."""

    place_hold: PlaceHold
    list_holds: ListHolds
    check_hold: CheckHold


def _code_signature(
    code_param: str, default_category: str
) -> tuple[Signature, Signature, Signature]:
    """Place, list, and check signatures naming the register's code."""
    positional = Parameter.POSITIONAL_OR_KEYWORD
    keyword_only = Parameter.KEYWORD_ONLY
    conn = Parameter("conn", positional, annotation=Connection)
    code = Parameter(code_param, positional, annotation=str)
    place = Signature(
        [
            conn,
            code,
            Parameter("reason", positional, annotation=str),
            Parameter("category", keyword_only, default=default_category, annotation=str),
            Parameter("severity", keyword_only, default="major", annotation=str),
            Parameter("note", keyword_only, default=None, annotation=str | None),
            Parameter("review_by", keyword_only, default=None, annotation=str | None),
            Parameter("actor", keyword_only, default=None, annotation=str | None),
        ],
        return_annotation=dict[str, Any],
    )
    listing = Signature(
        [
            conn,
            Parameter(code_param, keyword_only, default=None, annotation=str | None),
            Parameter("status", keyword_only, default=None, annotation=str | None),
            Parameter("category", keyword_only, default=None, annotation=str | None),
            Parameter("severity", keyword_only, default=None, annotation=str | None),
            Parameter("limit", keyword_only, default=200, annotation=int),
            Parameter("offset", keyword_only, default=0, annotation=int),
        ],
        return_annotation=list[dict[str, Any]],
    )
    check = Signature([conn, code], return_annotation=dict[str, Any])
    return place, listing, check


def _bind_arguments(
    signature: Signature, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Bind one call, raising TypeError as an explicit def would.

    ``Signature.bind`` wording ("missing a required argument",
    no function name) would tell callers these are bound
    functions, so the malformed shapes are judged here in the
    order a real call judges them -- multiple values, then an
    unexpected keyword, then too many positional arguments,
    then missing required arguments -- with the same messages.
    """
    parameters = list(signature.parameters.values())
    positional = [p for p in parameters if p.kind is Parameter.POSITIONAL_OR_KEYWORD]
    for keyword in kwargs:
        if any(p.name == keyword for p in positional[: len(args)]):
            raise TypeError(f"{name}() got multiple values for argument '{keyword}'")
    for keyword in kwargs:
        if keyword not in signature.parameters:
            raise TypeError(f"{name}() got an unexpected keyword argument '{keyword}'")
    if len(args) > len(positional):
        noun = "argument" if len(positional) == 1 else "arguments"
        raise TypeError(
            f"{name}() takes {len(positional)} positional {noun} but {len(args)} were given"
        )
    filled = {p.name for p in positional[: len(args)]} | set(kwargs)
    missing = [p.name for p in positional if p.name not in filled and p.default is Parameter.empty]
    if missing:
        quoted = [f"'{item}'" for item in missing]
        listed = (
            quoted[0]
            if len(quoted) == 1
            else " and ".join(quoted)
            if len(quoted) == 2
            else ", ".join(quoted[:-1]) + f", and {quoted[-1]}"
        )
        noun = "argument" if len(missing) == 1 else "arguments"
        raise TypeError(f"{name}() missing {len(missing)} required positional {noun}: {listed}")
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    return bound.arguments


def _finish_bound(function: Any, name: str, doc: str, signature: Signature) -> None:
    """Give a bound function the explicit wrapper's surface."""
    function.__name__ = name
    function.__qualname__ = name
    function.__doc__ = doc
    function.__signature__ = signature
    function.__annotations__ = {
        **{p.name: p.annotation for p in signature.parameters.values()},
        "return": signature.return_annotation,
    }
    function.__kwdefaults__ = {
        p.name: p.default
        for p in signature.parameters.values()
        if p.kind is Parameter.KEYWORD_ONLY and p.default is not Parameter.empty
    } or None


def hold_code_operations(
    spec: HoldRegister,
    *,
    code_param: str,
    check_name: str,
    default_category: str,
    place: PlaceCore,
    list_: ListCore,
    check: CheckCore,
) -> HoldCodeOperations:
    """Bind place/list/check to one register spec and code name.

    These three operations name the register code, and callers
    pass it by that keyword (``door_code=``, ``site_code=``),
    so each bound function carries a rebuilt
    :class:`inspect.Signature` spelling the register's own
    parameter name and category default, and binds its
    arguments through that signature -- keyword calls, missing
    arguments, and unexpected keywords behave as they did on
    the explicit wrappers. The cores live in
    ``holds_service``, which imports this module, so the
    register passes them in rather than this module importing
    them back.
    """
    place_signature, list_signature, check_signature = _code_signature(code_param, default_category)

    def bound_place_hold(*args: Any, **kwargs: Any) -> dict[str, Any]:
        values = _bind_arguments(place_signature, "place_hold", args, kwargs)
        return place(
            spec,
            values["conn"],
            values[code_param],
            values["reason"],
            category=values["category"],
            severity=values["severity"],
            note=values["note"],
            review_by=values["review_by"],
            actor=values["actor"],
        )

    def bound_list_holds(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        values = _bind_arguments(list_signature, "list_holds", args, kwargs)
        return list_(
            spec,
            values["conn"],
            code=values[code_param],
            status=values["status"],
            category=values["category"],
            severity=values["severity"],
            limit=values["limit"],
            offset=values["offset"],
        )

    def bound_check_hold(*args: Any, **kwargs: Any) -> dict[str, Any]:
        values = _bind_arguments(check_signature, check_name, args, kwargs)
        return check(spec, values["conn"], values[code_param])

    _finish_bound(
        bound_place_hold,
        "place_hold",
        f"Place a {spec.hold_phrase} on one {spec.key_noun} (see module docstring).",
        place_signature,
    )
    _finish_bound(
        bound_list_holds,
        "list_holds",
        "Holds newest first, filtered; filters judged before stored rows.",
        list_signature,
    )
    _finish_bound(
        bound_check_hold,
        check_name,
        f"Is the {spec.key_noun} under a {spec.hold_phrase} right now, and under which hold?",
        check_signature,
    )
    return HoldCodeOperations(
        place_hold=cast(PlaceHold, bound_place_hold),
        list_holds=cast(ListHolds, bound_list_holds),
        check_hold=cast(CheckHold, bound_check_hold),
    )
