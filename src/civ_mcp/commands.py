"""Which GameState methods are commands, and how an agent's params are checked.

A command is a ``GameState`` method marked with :func:`command`. Its name is
the action, and its parameters are the command's params.

Security: params come from the agent as untyped JSON, and most Lua builders
interpolate them straight into Lua source. :func:`bind_params` therefore lets
a value through only as the type its parameter declares, and every type it
knows is unable to carry Lua:

- ``int`` and ``bool``
- ``str``: only ``[A-Za-z0-9_]``, enough for every game identifier and unable
  to break out of a Lua string or expression
- ``FreeText``: any text, in a wrapper that refuses to be interpolated, so a
  Lua builder has to call ``.quoted()`` to embed it
- ``ResourceList``: type names with amounts
- ``list``, ``tuple``, ``dict`` and ``|`` of these

A parameter of any other type fails, so a new one has to be added here.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from types import NoneType, UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

from civ_mcp.lua._helpers import FreeText


class ParamError(ValueError):
    """A command was refused before it reached any Lua builder."""


def command(method: Callable | None = None, *, sync_after: bool = False) -> Any:
    """Mark a GameState method as a command agents may call.

    ``sync_after``: the method changes the game without
    ``command_runner.run_command``, which waits until InGame shows the result.
    The executor then waits after it, so that the next command does not see
    the state from before. That is for methods that wait for another player's
    answer or a screen, or that change GameCore directly.
    """

    def mark(method: Callable) -> Callable:
        method.is_command = True
        method.sync_after = sync_after
        return method

    return mark if method is None else mark(method)


# Names a param may also be given by: what older agent instructions, and so
# older diary plans, called it.
_PARAM_ALIASES: dict[str, str] = {
    "unit_index": "unit_id",
    "target_unit_index": "target_unit_id",
    "action_name": "action",
}

_IDENT_RE = re.compile(r"[A-Za-z0-9_]*")
_INT_STR_RE = re.compile(r"-?\d+")
# One entry of a resource list: a type, optionally followed by ":<amount>".
_RESOURCE_ENTRY_RE = re.compile(r"([A-Za-z0-9_]+)(?::(\d+))?")
_BOOL_WORDS = {"true": True, "yes": True, "false": False, "no": False}


class ResourceList(list[tuple[str, int | None]]):
    """Resources of a deal with their amounts, which agents write as
    ``"RESOURCE_IRON:20,RESOURCE_TEA"``."""

    @classmethod
    def parse(cls, text: str) -> ResourceList:
        """Raises :class:`ParamError` for an entry that is not a type name
        with an optional positive amount. Empty entries are skipped."""
        entries = cls()
        for raw in filter(None, (part.strip() for part in text.split(","))):
            m = _RESOURCE_ENTRY_RE.fullmatch(raw)
            if m is None:
                raise ParamError(
                    f"invalid resource entry {raw!r}: expected RESOURCE_TYPE or "
                    "RESOURCE_TYPE:<amount>"
                )
            amount = int(m.group(2)) if m.group(2) is not None else None
            if amount == 0:
                raise ParamError(
                    f"invalid resource entry {raw!r}: amount must be positive"
                )
            entries.append((m.group(1), amount))
        return entries


def bind_params(method: Callable, params: Any) -> dict[str, Any]:
    """The checked arguments for a command method.

    Raises :class:`ParamError` for a name the method does not declare, a value
    that is not of the declared type, and a missing param.
    """
    if not isinstance(params, dict):
        raise ParamError("params must be an object")
    declared, required = _declared_params(method)
    bound: dict[str, Any] = {}
    for key, value in params.items():
        name = _PARAM_ALIASES.get(key, key)
        if name not in declared:
            raise ParamError(
                f"unknown parameter {key!r} (it takes: {', '.join(declared) or 'none'})"
            )
        bound[name] = _checked(value, declared[name], name)
    missing = [name for name in required if name not in bound]
    if missing:
        raise ParamError(f"missing parameter: {', '.join(missing)}")
    return bound


def _declared_params(method: Callable) -> tuple[dict[str, Any], list[str]]:
    """The types of a method's parameters by name, and the required names.
    ``**terms: Unpack[SomeTypedDict]`` declares the dict's keys."""
    hints = get_type_hints(method)
    declared: dict[str, Any] = {}
    required: list[str] = []
    for p in inspect.signature(method).parameters.values():
        if p.kind is inspect.Parameter.VAR_KEYWORD:
            (typed_dict,) = get_args(hints[p.name])
            declared.update(get_type_hints(typed_dict))
            continue
        declared[p.name] = hints[p.name]
        if p.default is inspect.Parameter.empty:
            required.append(p.name)
    return declared, required


def _checked(value: Any, kind: Any, where: str) -> Any:
    """``value`` as the type ``kind``, or :class:`ParamError`."""
    origin, args = get_origin(kind), get_args(kind)
    if origin in (Union, UnionType):
        if value is None and NoneType in args:
            return None
        error: ParamError | None = None
        for option in args:
            if option is not NoneType:
                try:
                    return _checked(value, option, where)
                except ParamError as e:
                    error = error or e
        raise error
    if kind is int:
        return _as_int(value, where)
    if kind is bool:
        # Some agents send it as text.
        word = value.lower() if isinstance(value, str) else None
        if not isinstance(value, bool) and word not in _BOOL_WORDS:
            raise ParamError(f"{where} must be true or false, got {value!r}")
        return value if isinstance(value, bool) else _BOOL_WORDS[word]
    if kind in (str, FreeText, ResourceList) and not isinstance(value, str):
        raise ParamError(f"{where} must be a string, got {value!r}")
    if kind is str:
        if not _IDENT_RE.fullmatch(value):
            raise ParamError(
                f"{where} may only contain letters, digits and underscores, "
                f"got {value!r}"
            )
        return value
    if kind is FreeText:
        return FreeText(value)
    if kind is ResourceList:
        try:
            return ResourceList.parse(value)
        except ParamError as e:
            raise ParamError(f"{where}: {e}") from None
    if origin is list:
        if not isinstance(value, list):
            raise ParamError(f"{where} must be a list, got {value!r}")
        return [_checked(v, args[0], f"{where}[{i}]") for i, v in enumerate(value)]
    if origin is tuple:
        if not isinstance(value, list) or len(value) != len(args):
            raise ParamError(
                f"{where} must be a list of {len(args)} values, got {value!r}"
            )
        return tuple(
            _checked(v, a, f"{where}[{i}]")
            for i, (v, a) in enumerate(zip(value, args))
        )
    if origin is dict:
        if not isinstance(value, dict):
            raise ParamError(f"{where} must be an object, got {value!r}")
        return {
            _checked(k, args[0], f"a key of {where}"): _checked(
                v, args[1], f"{where}.{k}"
            )
            for k, v in value.items()
        }
    raise ParamError(f"{where} has the unsupported type {kind!r}")


def _as_int(value: Any, where: str) -> int:
    """Return ``value`` as an int, accepting ``3``, ``3.0`` and ``"3"``."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and _INT_STR_RE.fullmatch(value.strip()):
        return int(value)
    raise ParamError(f"{where} must be an integer, got {value!r}")
