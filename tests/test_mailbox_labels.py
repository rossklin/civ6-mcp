"""Tests for how a mailbox deal item is worded (deals.item_text).

The deal shim labels the human's items at serialization time with the shared
item text (mcpItemText; enum names and GameInfo only exist in the game's Lua
states), and the trade item check labels the cities, great works, captives
and agreements an agent names. The formatter shows a label as it is, with
fallbacks for unlabelled items.
"""

from civ_mcp.deal_mailbox import PendingProposal, SerializedDealItem
from civ_mcp.deals import deal_summary, item_text


def test_notification_summary_lists_both_sides():
    """The live T126 peace: Maya (P1) proposes peace to the human (P0), who
    returns Uxmal, for 50 gold."""
    peace = dict(item_type="AGREEMENT", amount=0, duration=0, subtype="MAKE_PEACE")
    proposal = PendingProposal(
        from_player=1,
        to_player=0,
        items_from_proposer=[
            SerializedDealItem(from_player_id=1, item_type="GOLD", amount=50, duration=0),
            SerializedDealItem(from_player_id=1, **peace),
        ],
        items_from_target=[
            SerializedDealItem(
                from_player_id=0, item_type="CITY", amount=0, duration=0,
                subtype=2, value_type=393221,
                label="city Uxmal [owner P0, id 393221], returned to its original owner from P0",
            ),
            SerializedDealItem(from_player_id=0, **peace),
        ],
    )
    assert deal_summary(proposal) == (
        "you give city Uxmal [owner P0, id 393221], returned to its original "
        "owner from P0, Agreement (MAKE_PEACE); you get 50 Gold, Agreement (MAKE_PEACE)"
    )


class TestFormatMailboxItemLabels:
    def test_agreement_with_label(self):
        item = SerializedDealItem(
            item_type="AGREEMENT",
            from_player_id=0,
            amount=0,
            duration=30,
            subtype=547027585,
            label="Peace Treaty",
        )
        assert item_text(item) == "Peace Treaty"

    def test_agreement_label_with_duration(self):
        item = SerializedDealItem(
            item_type="AGREEMENT",
            from_player_id=0,
            amount=0,
            duration=30,
            subtype=-12345,
            label="Joint War vs Rome (30 turns)",
        )
        assert item_text(item) == "Joint War vs Rome (30 turns)"

    def test_agreement_without_label_falls_back(self):
        """Legacy/agent-constructed items without a label keep the raw
        subtype rendering (execution-side items pass through here)."""
        item = SerializedDealItem(
            item_type="AGREEMENT",
            from_player_id=0,
            amount=0,
            duration=0,
            subtype="OPEN_BORDERS",
        )
        assert item_text(item) == "Agreement (OPEN_BORDERS)"

    def test_resource_prefers_label_then_name(self):
        """A label is the complete shared item text (mcpItemText): shown as
        it is."""
        shim_labeled = SerializedDealItem(
            item_type="RESOURCE",
            from_player_id=0,
            amount=1,
            duration=30,
            value_type=23,
            label="RESOURCE_COTTON (30 turns) from P0",
        )
        assert item_text(shim_labeled) == "RESOURCE_COTTON (30 turns) from P0"

        agent_named = SerializedDealItem(
            item_type="RESOURCE",
            from_player_id=0,
            amount=1,
            duration=30,
            name="COTTON",
        )
        assert item_text(agent_named) == "COTTON (30 turns)"

        legacy = SerializedDealItem(
            item_type="RESOURCE",
            from_player_id=0,
            amount=1,
            duration=30,
            value_type=23,
        )
        assert item_text(legacy) == "Resource (id=23) (30 turns)"

    def test_strategic_resource_is_a_lump_sum(self):
        item = SerializedDealItem(
            item_type="RESOURCE",
            from_player_id=0,
            amount=20,
            duration=0,
            name="RESOURCE_IRON",
        )
        assert item_text(item) == "20 RESOURCE_IRON"

    def test_gold_unchanged(self):
        item = SerializedDealItem(
            item_type="GOLD", from_player_id=0, amount=5, duration=30
        )
        assert item_text(item) == "5 Gold per turn (30 turns)"
