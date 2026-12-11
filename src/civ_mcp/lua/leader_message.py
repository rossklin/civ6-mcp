"""Lua builders for showing an agent's chat message on the leader screen.

The message itself is already in the human's chat panel. These builders add
the immersive part: a clickable notification, and on click the native leader
screen with the text and a "Respond" / "Ignore" choice.
"""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    SENTINEL,
    FreeText,
    load_lua_template,
    lua_quote,
    lua_user_notification,
)

#: The speech bubble does not scroll, so longer text is cut off here and the
#: human is pointed to the chat panel, which has all of it.
LEADER_TEXT_LIMIT = 600
_CONTINUED = " ... (continued in chat)"

#: Leader animations an agent may pick for a message: a mood, and either the
#: idle pose or a gesture that plays once before the leader settles. These are
#: the unvoiced rows of the game's LeaderAnimations table. The voiced ones
#: (KUDOS, WARNING, ENRAGED, ...) are left out: when one ends, the view fades
#: into its cinema layout, which hides the speech bubble and the buttons.
LEADER_ANIMATIONS: tuple[str, ...] = tuple(
    f"{mood}_{gesture}"
    for mood in ("HAPPY", "NEUTRAL", "UNHAPPY")
    for gesture in ("IDLE", "POSITIVE", "NEGATIVE")
)


def format_leader_text(texts: list[str]) -> FreeText:
    """Join one leader's messages into the text for the speech bubble.

    Messages are separated by a blank line. Line breaks become the game's
    ``[NEWLINE]`` tag, and the result is capped at :data:`LEADER_TEXT_LIMIT`
    characters.
    """
    joined = "\n\n".join(t.strip() for t in texts if t.strip())
    if len(joined) > LEADER_TEXT_LIMIT:
        joined = joined[:LEADER_TEXT_LIMIT].rstrip() + _CONTINUED
    joined = joined.replace("\r", "").replace("\n", "[NEWLINE]")
    return FreeText(joined)


def build_show_leader_message(
    agent_pid: int, text: FreeText, animation: str = ""
) -> str:
    """Lua (DiplomacyActionView state) that opens the leader screen for
    *agent_pid* with *text* in the speech bubble.

    *animation* is one of :data:`LEADER_ANIMATIONS`, or empty for the idle
    pose of the mood the engine reports for that civ.

    Prints ``LEADER_MESSAGE_SHOWN|<pid>`` on success and an ``ERR:`` line
    otherwise. Must run while the human is the local player.
    """
    if not isinstance(text, FreeText):
        raise TypeError("leader message text must be a FreeText")
    if animation and animation not in LEADER_ANIMATIONS:
        raise ValueError(f"unknown leader animation: {animation!r}")
    # The text goes in last, so a tag written inside a message stays as it is.
    return (
        load_lua_template("leader_message.lua")
        .replace("__MCP_AGENT_ID__", str(int(agent_pid)))
        .replace("__MCP_ANIMATION__", animation)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_TEXT__", text.quoted())
    )


def build_send_chat_notification(human_pid: int, from_pid: int, summary: str) -> str:
    """Lua (InGame state) that sends the human a clickable notification for
    unread messages from *from_pid*. *summary* is the visible text."""
    return (
        load_lua_template("chat_notification.lua")
        .replace("__LUA_USER_NOTIFICATION__", lua_user_notification())
        .replace("__MCP_HUMAN_ID__", str(int(human_pid)))
        .replace("__MCP_FROM_ID__", str(int(from_pid)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_SUMMARY__", lua_quote(summary))
    )
