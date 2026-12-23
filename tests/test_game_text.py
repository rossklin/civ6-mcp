"""Plain text from the game's marked-up text (civ_mcp.game_text)."""

from __future__ import annotations

from civ_mcp.game_text import clean_game_text, strip_markup


def test_clean_game_text_handles_the_tags_seen_live():
    assert clean_game_text("[COLOR_RED]-36[ENDCOLOR]") == "-36"
    assert clean_game_text("[COLOR_FLOAT_FAITH]+58 [ICON_Faith][ENDCOLOR]") == (
        "+58 Faith"
    )
    assert clean_game_text(
        "You received 58 [ICON_Faith] Faith in plunder from your pillaging."
    ) == "You received 58 Faith in plunder from your pillaging."
    assert clean_game_text("[Icon_Housing] Housing[NEWLINE]low") == "Housing; low"
    assert clean_game_text(
        "You [ICON_GoingTo] Trajan [ICON_RESOURCE_COTTON]Cotton[NEWLINE]"
        "You [ICON_GoingTo] Pedro II [ICON_RESOURCE_COTTON]Cotton"
    ) == "You -> Trajan Cotton; You -> Pedro II Cotton"
    assert clean_game_text("[ICON_RESOURCE_IVORY]Ivory") == "Ivory"
    assert clean_game_text(
        "difficulty gaining new [ICON_Citizen] Citizens."
    ) == "difficulty gaining new Citizens."


def test_icon_named_by_one_of_the_next_three_words_is_dropped():
    assert strip_markup("+5 [ICON_Strength] Combat Strength") == "+5 Combat Strength"
    # Seen live: Discipline and the Great Works lines.
    assert strip_markup("+5 [ICON_Strength] Unit Combat Strength when") == (
        "+5 Unit Combat Strength when"
    )
    assert strip_markup("Pratima-nataka ([ICON_GreatWork_Writing] Writing).") == (
        "Pratima-nataka (Writing)."
    )
    assert strip_markup("+1 [ICON_GreatPerson] Great People points") == (
        "+1 Great People points"
    )
    assert strip_markup("+1 [ICON_Amenities] Amenity") == "+1 Amenity"
    assert strip_markup("+1 [ICON_TradeRoute] Trade Route capacity") == (
        "+1 Trade Route capacity"
    )
    # A number counts as a word. Seen live: a city-state quest's reward.
    assert strip_markup("Reward: [ICON_Envoy] 1 Envoy") == "Reward: 1 Envoy"


def test_icon_without_its_word_becomes_the_word():
    assert strip_markup("+2 [ICON_Production] in this city") == (
        "+2 Production in this city"
    )
    assert strip_markup("+3[ICON_Gold], +1[ICON_GreatPerson].") == (
        "+3 Gold, +1 Great Person."
    )
    assert strip_markup("Costs 50[ICON_FAITH]") == "Costs 50 Faith"
    assert strip_markup("(+2[ICON_Science])") == "(+2 Science)"


def test_tags_next_to_each_other_are_spaced_once():
    assert strip_markup("+58[ENDCOLOR][ICON_Faith]") == "+58 Faith"
    assert strip_markup("[ICON_Food][ICON_Production] yields") == (
        "Food Production yields"
    )
    assert strip_markup("[ICON_Science][COLOR:ResScienceLabelCS]+6[ENDCOLOR] total") == (
        "Science +6 total"
    )
    assert strip_markup("a [COLOR_Green]b[ENDCOLOR] c") == "a b c"
    assert strip_markup("a[/COLOR] b") == "a b"


def test_newline_tags():
    assert strip_markup("Bonuses:[NEWLINE]+2 Food") == "Bonuses: +2 Food"
    assert strip_markup("One.[NEWLINE][NEWLINE]Two") == "One. Two"
    assert strip_markup("one [NEWLINE] two") == "one; two"
    assert strip_markup("[NEWLINE]start and end[NEWLINE]") == "start and end"
    assert strip_markup("Effects:[NEWLINE][ICON_Bullet]+2 Food[NEWLINE][ICON_Bullet]+1 Gold") == (
        "Effects: +2 Food; +1 Gold"
    )


def test_result_structure_and_other_brackets_are_kept():
    text = (
        "## Units\n"
        "  Warrior [id:5] at (3,4)\n"
        "    Agenda: [Hidden] Cultured — Likes civs with [ICON_Culture] Culture.\n"
        "  T12 -3 Spy caught [perpetrator: Rome]\n"
        "    \n"
        "\tcolumns  stay  aligned"
    )
    assert strip_markup(text) == text.replace("[ICON_Culture] ", "")


def test_text_without_markup_is_unchanged():
    for text in ("", "no tags", "a [b] c", "2 2 tiles", "list[1]", "x  y\n  z"):
        assert strip_markup(text) == text


def test_markup_is_matched_in_any_case():
    assert strip_markup("+1 [Icon_Science] Science, [color_red]x[endcolor][newline]y") == (
        "+1 Science, x; y"
    )


def test_strip_markup_is_idempotent():
    text = "+2 [ICON_Production][NEWLINE][COLOR_RED]-1[ENDCOLOR] [ICON_Gold] Gold"
    once = strip_markup(text)
    assert strip_markup(once) == once
