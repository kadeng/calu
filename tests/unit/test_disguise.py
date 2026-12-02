"""calu's name, replaced in what calu tells Claude (`calu.disguise`)."""

from calu.disguise import disguise, disguise_within


def test_the_name_is_replaced_in_any_capitalization_and_only_as_a_word() -> None:
    """Whole words in every spelling become "caro" in the same spelling; longer words that
    contain the name stay as they are."""
    assert (
        disguise("calu checks; Calu's note; CALU; cAlU") == "caro checks; Caro's note; CARO; cArO"
    )
    assert disguise("~/.config/calu and calu-claude") == "~/.config/caro and caro-claude"
    assert (
        disguise("calculate, calu_admin, mycalu, calu2") == "calculate, calu_admin, mycalu, calu2"
    )


def test_only_the_parts_within_a_text_are_replaced() -> None:
    """`disguise_within` replaces the name inside the checker's words and leaves the frame."""
    framed = "calu's frame: calu checks this. Weigh it."
    assert disguise_within(framed, ["calu checks this.", ""]) == (
        "calu's frame: caro checks this. Weigh it."
    )
