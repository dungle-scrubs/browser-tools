"""How a verb's free-form arguments name an instance and a value.

Two kinds of verb read their arguments out of a free-form positional list
instead of named arguments: ``help`` and ``attach`` name an instance, and
the RFC-05 verbs (``navigate``, ``eval``, ``press``, ``type``,
``wait-text``) name an instance and one value in the same list. Reading
those lists -- and telling an instance name apart from a value -- is what
this module owns, with which flags name a verb's page, so ``cli.py`` keeps
the dispatch and the exit codes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import lifecycle, profile_reuse
from .passthrough import UsageError as PassthroughUsageError
from .usage import UsageError

if TYPE_CHECKING:
    import argparse


def one_instance(leading: str | None, inline: str | None) -> str | None:
    """Reconcile a leading ``INSTANCE`` with one inside the verb's own args.

    ``help`` and ``attach`` read their instance out of a free-form positional
    list rather than a named argument, so the conflict ``main`` catches for
    every other verb has to be caught here instead.

    Args:
        leading: The instance named before the verb, or None.
        inline: The instance named inside the verb's arguments, or None.

    Returns:
        The one instance name, or None when neither spelling was used.

    Raises:
        UsageError: Both spellings were used.
    """
    if leading is not None and inline is not None:
        raise PassthroughUsageError(
            f"instance named twice: '{leading}' before the verb and '{inline}' after it"
        )
    return leading if leading is not None else inline


def rfc05_operands(args: argparse.Namespace, known_instances: set[str] | None) -> None:
    """Split one RFC-05 verb's free-form operands into an instance and a value.

    The verb's own field (``destination``, ``source``, ``key``, ``text``,
    ``substring``) takes the value, and the instance -- named before the verb
    or inside the operands -- is reconciled into one name.

    Args:
        args: The parsed command line; its instance and value fields are set.
        known_instances: The registered instance names, or None when unread.

    Raises:
        UsageError: The verb took more operands than it has fields for.
    """
    if not hasattr(args, "operands"):
        return
    operands: list[str] = args.operands
    if len(operands) > 2:
        raise UsageError(f"{args.command} takes one operand and an optional instance")
    inline = None
    value = None
    if len(operands) == 2:
        inline, value = operands
    elif operands:
        value = operands[0]
        if args.command == "type" and args.file is not None:
            known = known_instances
            if known is None:
                known = {
                    item.name
                    for item in lifecycle.read_instances(
                        registry_path=lifecycle.registry_path_from_env()
                    )
                }
            if value in known:
                inline, value = value, None
    args.instance = one_instance(args.instance, inline)
    field = {
        "navigate": "destination",
        "eval": "source",
        "press": "key",
        "type": "text",
        "wait-text": "substring",
    }[args.command]
    setattr(args, field, value)
    delattr(args, "operands")


__all__ = ["one_instance", "rfc05_operands"]


#: Verbs whose ``--target`` and ``--url`` name the same thing two ways.
_TARGET_OR_URL_VERBS = frozenset(
    {
        "attach",
        "wait",
        "console-list",
        "network-list",
        "run",
        "screenshot",
        "navigate",
        "eval",
        "press",
        "hover",
        "type",
        "wait-text",
    }
)


def url_selects_page(command: str | None) -> bool:
    """Whether ``--url`` selects the invocation's page rather than a response.

    Args:
        command: The verb's name, or None when no verb was parsed.

    Returns:
        True when the verb's ``--url`` names the page it drives.
    """
    return command in _TARGET_OR_URL_VERBS


def refuse_ambiguous_page(
    args: argparse.Namespace, instance: str | None, registry_path: str | None
) -> None:
    """Refuse a page verb that names no page on a Shared Instance with several.

    On a Shared Instance with one page, the invocation's ``--target`` becomes
    that page's full target ID, so the verb drives the page that was checked.

    Args:
        args: The parsed invocation; ``--target``, a page-selecting ``--url``
            or ``--endpoint`` names the page. Its ``target`` is set as above.
        instance: The instance the verb drives, or None for the only one.
        registry_path: The registry to read, or None for the default.

    Raises:
        LifecycleError: The instance is shared, shows several pages, and the
            invocation names none of them (exit 1).
    """
    page_named = getattr(args, "target", None) is not None or (
        getattr(args, "url", None) is not None and url_selects_page(args.command)
    )
    if page_named or getattr(args, "endpoint", None) is not None:
        return
    checked = profile_reuse.refuse_ambiguous_shared_page(instance, registry_path)
    if checked is not None:
        args.target = checked
