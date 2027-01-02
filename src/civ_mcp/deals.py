"""Deals an agent proposes or accepts (propose_trade, propose_peace,
form_alliance, respond_to_trade).

The terms arrive as flat params (:class:`TradeTerms`) and become deal items,
checked against what the engine says each side can trade right now. The items
then go to a built-in AI civ (``GameState._deal``) or, for a managed civ, into
the deal mailbox, and are executed from there when the target accepts.
"""

from __future__ import annotations

import logging
from typing import TypedDict

from civ_mcp import handoff
from civ_mcp.commands import ResourceList
from civ_mcp.connection import GameConnection
from civ_mcp.deal_mailbox import DealMailbox, PendingProposal, SerializedDealItem
from civ_mcp.lua._helpers import _int
from civ_mcp.lua.diplomacy import (
    MULTI_TURN_DEAL_DURATION,
    build_check_proposal_eligibility,
    build_trade_items_check,
    deal_invalid_reason,
    log_deal_warnings,
)

log = logging.getLogger(__name__)


class TradeTerms(TypedDict, total=False):
    """The params that put trade items into a deal: ``offer_*`` is what the
    proposer gives, ``request_*`` what the other civ gives."""

    offer_gold: int
    offer_gold_per_turn: int
    offer_favor: int
    offer_resources: ResourceList
    offer_cities: list[tuple[int, int]]  # (owner player ID, city ID)
    offer_great_works: list[int]
    offer_captives: list[int]
    offer_open_borders: bool
    offer_third_party_war: int
    request_gold: int
    request_gold_per_turn: int
    request_favor: int
    request_resources: ResourceList
    request_cities: list[tuple[int, int]]
    request_great_works: list[int]
    request_captives: list[int]
    request_open_borders: bool
    request_third_party_war: int
    # Both sides commit to these
    joint_war_target: int
    research_agreement_tech: str


class TermsError(Exception):
    """The terms of a deal were refused; the message is for the agent."""


async def resolve_terms(
    conn: GameConnection, proposer_pid: int, target_pid: int, terms: TradeTerms
) -> tuple[list[dict], list[dict]]:
    """The deal items each side gives, ``(offer, request)``, as
    :meth:`SerializedDealItem.from_params` takes them.

    Raises :class:`TermsError` when the game would not accept an item, so a
    mailbox proposal is refused when it is made rather than when it is
    accepted.
    """
    await _check_open_borders_civics(conn, proposer_pid, target_pid, terms)
    resolved = await _check_trade_items(conn, proposer_pid, target_pid, terms)
    return (
        resolved["offer"] + _simple_items(terms, "offer"),
        resolved["request"] + _simple_items(terms, "request"),
    )


def _simple_items(terms: TradeTerms, side: str) -> list[dict]:
    """The items of one side that need nothing from the engine."""
    items: list[dict] = []
    if (gold := terms.get(f"{side}_gold", 0)) > 0:
        items.append({"type": "GOLD", "amount": gold, "duration": 0})
    if (per_turn := terms.get(f"{side}_gold_per_turn", 0)) > 0:
        items.append(
            {"type": "GOLD", "amount": per_turn, "duration": MULTI_TURN_DEAL_DURATION}
        )
    if (favor := terms.get(f"{side}_favor", 0)) > 0:
        items.append({"type": "FAVOR", "amount": favor})
    if terms.get(f"{side}_open_borders"):
        items.append({"type": "AGREEMENT", "subtype": "OPEN_BORDERS"})
    return items


def _trade_item_refs(
    terms: TradeTerms, proposer_pid: int, target_pid: int
) -> list[tuple[str, dict, int | None]]:
    """The items that are resolved against the engine, as ``(side, ref,
    amount)``: ``ref`` is the :func:`build_trade_items_check` entry, ``amount``
    the one the agent gave for a resource."""
    refs: list[tuple[str, dict, int | None]] = []
    for side, giver, receiver in (
        ("offer", proposer_pid, target_pid),
        ("request", target_pid, proposer_pid),
    ):
        base = {"from": giver, "to": receiver}
        for name, amount in terms.get(f"{side}_resources", ()):
            refs.append((side, {"kind": "RESOURCE", **base, "name": name}, amount))
        for owner, city_id in terms.get(f"{side}_cities", ()):
            refs.append((side, {"kind": "CITY", **base, "owner": owner, "id": city_id}, None))
        for index in terms.get(f"{side}_great_works", ()):
            refs.append((side, {"kind": "GREATWORK", **base, "id": index}, None))
        for captive in terms.get(f"{side}_captives", ()):
            refs.append((side, {"kind": "CAPTIVE", **base, "id": captive}, None))
        # Both sides commit to a joint war, so each side gets the item.
        for sub, key in (
            ("THIRD_PARTY_WAR", f"{side}_third_party_war"),
            ("JOINT_WAR", "joint_war_target"),
        ):
            if key in terms:
                ref = {"kind": "AGREEMENT", **base, "sub": sub, "value": terms[key]}
                refs.append((side, ref, None))
    if terms.get("research_agreement_tech"):
        ref = {
            "kind": "AGREEMENT", "from": proposer_pid, "to": target_pid,
            "sub": "RESEARCH_AGREEMENT", "tech": terms["research_agreement_tech"],
        }
        refs.append(("offer", ref, None))
    return refs


def _resource_item(ref: dict, amount: int | None, parts: list[str]) -> dict:
    """The deal item for a resource the check resolved (``REF|i|RES|...``).

    The engine trades an accumulating (strategic) resource as a lump sum of a
    given amount and any other (luxury) resource as one copy for 30 turns, so
    a strategic entry must carry an amount (``RESOURCE_IRON:20``), a luxury
    entry must not, and the giver must have enough to give.
    """
    name, giver, receiver = ref["name"], ref["from"], ref["to"]
    lump, res_class, max_amount, valid = parts[0] == "1", parts[1], _int(parts[2]), parts[3] == "1"
    if max_amount <= 0:
        why = "bonus resources cannot be traded" if res_class == "RESOURCECLASS_BONUS" else "none to trade"
        raise TermsError(f"P{giver} has no {name} to trade ({why}).")
    if lump and amount is None:
        raise TermsError(
            f"{name} is a strategic resource, traded as a one-off amount: give the "
            f"amount, e.g. {name}:{max(1, min(max_amount, 10))} (P{giver} can give "
            f"up to {max_amount})."
        )
    if not lump and amount is not None:
        raise TermsError(
            f"{name} is traded as one copy for {MULTI_TURN_DEAL_DURATION} turns: "
            f"give it without an amount ({name})."
        )
    if lump and amount > max_amount:
        raise TermsError(f"P{giver} can give at most {max_amount} {name}, not {amount}.")
    if not valid:
        raise TermsError(
            f"P{receiver} cannot take {name} now (the game reports no room under its cap)."
        )
    if lump:
        return {"type": "RESOURCE", "name": name, "amount": amount, "duration": 0}
    return {
        "type": "RESOURCE", "name": name, "amount": 1, "duration": MULTI_TURN_DEAL_DURATION,
    }


def _resolved_item(ref: dict, parts: list[str]) -> dict:
    """The deal item for a city, great work, captive or agreement the check
    resolved (``REF|i|OK|<subtype>|<value>|<war type>|<duration>|<text>``),
    with the engine's values."""
    subtype, value, war_type, duration = (_int(p) for p in parts[:4])
    label = "|".join(parts[4:])
    kind = ref["kind"]
    if kind == "CITY":
        return {"type": "CITY", "subtype": subtype, "value_type": value, "label": label}
    if kind == "GREATWORK":
        return {"type": "GREAT_WORK", "subtype": subtype, "value_type": value, "label": label}
    if kind == "CAPTIVE":
        return {"type": "CAPTIVE", "value_type": value, "label": label}
    return {
        "type": "AGREEMENT", "subtype": ref["sub"], "value_type": value,
        "war_type": war_type, "duration": duration, "label": label,
    }


async def _check_trade_items(
    conn: GameConnection, proposer_pid: int, target_pid: int, terms: TradeTerms
) -> dict[str, list[dict]]:
    """Resolve the items of a deal against the live game.

    Resources, cities, great works, captives and war/research agreements are
    matched against the engine's possible deal items (trade_items_check.lua),
    which also gives the values their deal items need (a city's subtype, a
    great work's type, a war's WarType). Returns them under ``"offer"`` and
    ``"request"``; raises :class:`TermsError` with everything that was wrong.
    """
    items: dict[str, list[dict]] = {"offer": [], "request": []}
    refs = _trade_item_refs(terms, proposer_pid, target_pid)
    if not refs:
        return items
    try:
        lines = await conn.execute_write(
            build_trade_items_check([ref for _, ref, _ in refs])
        )
    except Exception as e:
        log.warning("Trade item check failed", exc_info=True)
        raise TermsError(f"trade item check failed: {e}") from e

    results: dict[int, list[str]] = {}
    for line in lines:
        parts = line.split("|")
        if parts[0] == "REF" and len(parts) >= 3:
            results[_int(parts[1])] = parts[2:]

    errors: list[str] = []
    for i, (side, ref, amount) in enumerate(refs):
        result = results.get(i)
        if result is None:
            log.warning("Trade item check gave no result for %s: %s", ref, lines)
            errors.append(f"the trade item check gave no result for {ref}.")
        elif result[0] == "RES":
            try:
                items[side].append(_resource_item(ref, amount, result[1:]))
            except TermsError as e:
                errors.append(str(e))
        elif result[0] == "OK":
            items[side].append(_resolved_item(ref, result[1:]))
        elif result[0] == "ERR":
            log.warning("Trade item check failed for %s: %s", ref, result)
            errors.append(f"could not read the tradeable items from the game ({'|'.join(result[1:])}).")
        else:  # NO
            errors.append("|".join(result[1:]) + ".")
    if errors:
        # A joint war is checked for both sides, usually with the same reason.
        raise TermsError(" ".join(dict.fromkeys(errors)))
    return items


async def _check_open_borders_civics(
    conn: GameConnection, proposer_pid: int, target_pid: int, terms: TradeTerms
) -> None:
    """Raise :class:`TermsError` when a party that grants Open Borders lacks
    the Early Empire civic, which unlocks it.

    A mailbox deal is forced through without the engine's own validation, so
    the engine would not refuse it.
    """
    granting = [
        pid
        for pid, key in (
            (proposer_pid, "offer_open_borders"),
            (target_pid, "request_open_borders"),
        )
        if terms.get(key)
    ]
    if not granting:
        return
    # HasCivic is GameCore-safe, so execute_read suffices.
    # Output: EE|<pid>=0|<pid>=1
    checks = ' .. "|" .. '.join(f'"{pid}=" .. hasEE({pid})' for pid in granting)
    lua = (
        'local ee = GameInfo.Civics["CIVIC_EARLY_EMPIRE"] '
        "local function hasEE(pid) "
        "  local ok, res = pcall(function() return Players[pid]:GetCulture():HasCivic(ee.Index) end) "
        '  return (ok and res == true) and "1" or "0" '
        "end "
        f'print("EE|" .. {checks}) '
        'print("---END---")'
    )
    try:
        lines = await conn.execute_read(lua)
    except Exception as e:
        log.warning("Open Borders civic check failed", exc_info=True)
        raise TermsError(f"Open Borders civic check failed: {e}") from e
    found = next((line[3:].split("|") for line in lines if line.startswith("EE|")), None)
    if found is None:
        log.warning("Open Borders civic check gave no result: %s", lines)
        raise TermsError(
            "Open Borders requires the Early Empire civic, but the civic "
            "status check returned no result."
        )
    for pid in granting:
        if f"{pid}=1" not in found:
            who = f"you (P{pid}) do" if pid == proposer_pid else f"P{pid} does"
            raise TermsError(
                f"Open Borders requires the Early Empire civic, which {who} not have."
            )


async def check_eligibility(conn: GameConnection, target_pid: int, kind: str) -> None:
    """Raise :class:`TermsError` when peace (``MAKE_PEACE``) or an alliance
    (``ALLIANCE``) cannot be agreed with the player now. The engine path makes
    the same check in its script."""
    try:
        lines = await conn.execute_write(
            build_check_proposal_eligibility(target_pid, kind), perspective=False
        )
    except Exception as e:
        log.warning("Eligibility check failed", exc_info=True)
        raise TermsError(f"eligibility check failed: {e}") from e
    for line in lines:
        if line.startswith("OK|"):
            return
        if line.startswith("ERR:"):
            raise TermsError(line[4:])
    log.warning("Eligibility check returned no result: %s", lines)
    raise TermsError("eligibility check returned no result")


def file_proposal(
    mailbox: DealMailbox,
    proposer_pid: int,
    target_pid: int,
    offer: list[dict],
    request: list[dict],
) -> str:
    """Put an agent's deal into the mailbox; the result text for the agent."""
    proposal_id = mailbox.propose(
        PendingProposal(
            from_player=proposer_pid,
            to_player=target_pid,
            items_from_proposer=[
                SerializedDealItem.from_params(item, proposer_pid) for item in offer
            ],
            items_from_target=[
                SerializedDealItem.from_params(item, target_pid) for item in request
            ],
            proposed_by="agent",
        )
    )
    return (
        f"Trade proposed to P{target_pid} — awaiting response. "
        f"Proposal: {proposal_id}"
    )


async def execute_mailbox_deal(
    conn: GameConnection,
    mailbox: DealMailbox,
    proposal: PendingProposal,
    accepter_pid: int,
) -> str:
    """Execute a mailbox proposal its target has accepted."""
    lua = handoff.build_execute_deal_lua(proposal, accepter_pid)
    # Take the proposal before the first await: an accept that arrives while
    # this one is executing must not run the deal a second time.
    if mailbox.begin_execution(proposal.proposal_id) is None:
        log.warning(
            "Proposal %s was accepted twice; the second accept was ignored",
            proposal.proposal_id,
        )
        return (
            f"Proposal {proposal.proposal_id} is no longer pending: it has "
            "already been answered or is being executed."
        )
    try:
        lines = await conn.execute_write(lua, perspective=False)
        log_deal_warnings(lines)
    except Exception as e:
        log.warning(
            "Execution of proposal %s failed; it stays pending",
            proposal.proposal_id,
            exc_info=True,
        )
        mailbox.abort_execution(proposal.proposal_id)
        return f"Deal execution failed: {e}"
    reason = deal_invalid_reason(lines)
    if reason is not None:
        mailbox.invalidate(proposal.proposal_id, reason)
        return (
            f"The deal can no longer go through and was cancelled: {reason}. "
            f"P{proposal.from_player} will be told."
        )
    result = next((l for l in lines if l.startswith("DEAL_EXECUTED|")), None)
    if result is None:
        log.warning(
            "Execution of proposal %s gave no result; it stays pending: %s",
            proposal.proposal_id,
            lines,
        )
        mailbox.abort_execution(proposal.proposal_id)
        return f"Deal execution failed: {' '.join(lines) or 'no output'}"
    mailbox.accept(proposal.proposal_id)
    return (
        f"Deal accepted and executed: {result}\n"
        f"Proposal {proposal.proposal_id} resolved."
    )


def deal_summary(proposal: PendingProposal, for_proposer: bool = False) -> str:
    """Both sides of a mailbox proposal in one line: what the reader gives and
    what it gets. The reader is the proposal's target, or its proposer with
    *for_proposer*."""

    def items(side: list[SerializedDealItem]) -> str:
        return ", ".join(item_text(it) for it in side) or "nothing"

    give, get = proposal.items_from_target, proposal.items_from_proposer
    if for_proposer:
        give, get = get, give
    return f"you give {items(give)}; you get {items(get)}"


def item_text(item: SerializedDealItem) -> str:
    """A mailbox deal item in words.

    The label, when the item has one, is the shared deal item text
    (``mcpItemText`` in deal_helpers.lua): the deal shim sets it on items the
    human built, and the trade item check on cities, great works, captives and
    agreements an agent named. Other items are described from their fields.
    """
    if item.label:
        return item.label
    t = item.item_type.upper()
    if t == "GOLD":
        if item.duration > 0:
            return f"{item.amount} Gold per turn ({item.duration} turns)"
        return f"{item.amount} Gold"
    if t == "RESOURCE":
        base = item.name or f"Resource (id={item.value_type})"
        if item.duration > 0:
            # Luxury: copies for a number of turns.
            copies = f" x{item.amount}" if item.amount != 1 else ""
            return f"{base}{copies} ({item.duration} turns)"
        # Strategic: a one-off amount.
        return f"{item.amount} {base}"
    if t == "FAVOR":
        return f"{item.amount} Diplomatic Favor"
    if t == "AGREEMENT":
        return f"Agreement ({item.subtype})"
    log.warning("Mailbox item without a label: %s", item)
    return f"{t} (value={item.value_type}, amount={item.amount})"
