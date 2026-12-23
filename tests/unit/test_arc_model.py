"""ARC's names, nicks, message texts and mentions (`calu.arc.model`)."""

import pytest

from calu.arc.model import (
    ArcError,
    channel_name,
    extra_json,
    free_nick,
    mentions,
    message_text,
    nick_from,
    nick_name,
    tagged,
    topic_text,
)


def test_a_channel_name_is_stored_with_its_hash_in_lower_case() -> None:
    assert channel_name("calu-dev") == "#calu-dev"  # a shell eats "#..." as a comment
    assert channel_name(" #Calu_Dev ") == "#calu_dev"
    assert channel_name("#" + "a" * 32) == "#" + "a" * 32
    for bad in ("", "#", "##x", "#a b", "#ä", "#" + "a" * 33, "#a/b"):
        with pytest.raises(ArcError, match="no channel name"):
            channel_name(bad)


def test_a_nick_is_lower_case_and_may_be_typed_with_an_at_sign() -> None:
    assert nick_name("@Backend") == "backend"
    assert nick_name("a" * 24) == "a" * 24
    for bad in ("", "a b", "a" * 25, "näme", "a:b"):
        with pytest.raises(ArcError, match="no nick"):
            nick_name(bad)


def test_notify_is_a_tag_for_everybody_and_no_nick() -> None:
    with pytest.raises(ArcError, match="cannot be a nick"):
        nick_name("Notify")
    assert tagged("@notify: main is red", "notify") and tagged("hey @NOTIFY", "Notify")
    assert tagged("(@3f2a9c11)", "3f2a9c11")
    for text in ("notify me", "mail a@notify.org", "@notify-me", "@@notify", "@notifyall"):
        assert not tagged(text, "notify")
    assert not tagged("@ anything", "")


def test_a_nick_is_made_from_any_name() -> None:
    assert nick_from("Calu Backend (2)") == "calu-backend-2"
    assert nick_from("/home/kai/projects/calu") == "home-kai-projects-calu"
    assert nick_from("x" * 30) == "x" * 24
    assert nick_from("a" * 23 + "!!b") == "a" * 23  # no "-" is left at the cut
    assert nick_from("???") == "agent" and nick_from("", "user") == "user"
    nick_name(nick_from("Ünïcode Näme"))  # whatever comes out is a valid nick


def test_a_taken_nick_gets_the_first_free_number() -> None:
    assert free_nick("backend", set()) == "backend"
    assert free_nick("backend", {"backend"}) == "backend-2"
    assert free_nick("backend", {"backend", "backend-2", "backend-3"}) == "backend-4"
    long = "a" * 24
    assert free_nick(long, {long}) == "a" * 22 + "-2"


def test_a_message_is_one_short_line_of_plain_text() -> None:
    assert message_text("  pushed to main  ") == "pushed to main"
    assert message_text("x" * 400) == "x" * 400
    assert message_text("see src/a.py:12 and `calu arc list`").startswith("see")
    for text, why in (
        ("   ", "empty"),
        ("a\nb", "one line"),
        ("a\r\nb", "one line"),
        ("```py", "no code"),
        ("~~~", "no code"),
        ("tab\there", "control"),
        ("esc\x1b[2J", "control"),
        ("x" * 401, "has 401 characters"),
    ):
        with pytest.raises(ArcError, match=why):
            message_text(text)
    # The setting can raise the limit, never beyond the table's bound.
    assert len(message_text("x" * 1000, max_chars=1000)) == 1000
    with pytest.raises(ArcError, match="at most 1000"):
        message_text("x" * 1001, max_chars=9999)
    with pytest.raises(ArcError, match="at most 50"):
        message_text("x" * 51, max_chars=50)


def test_a_topic_is_one_line_and_may_be_empty() -> None:
    assert topic_text("  release 0.2 ") == "release 0.2"
    assert topic_text("") == ""
    with pytest.raises(ArcError, match="control"):
        topic_text("two\nlines")
    with pytest.raises(ArcError, match="at most 300"):
        topic_text("t" * 301)


@pytest.mark.parametrize(
    "text",
    [
        "backend: rebase please",
        "Backend, are you there?",
        "ask @backend about it",
        "@BACKEND",
        "thanks. backend: one more thing",
        "(@backend)",
    ],
)
def test_a_message_that_names_a_member_mentions_it(text: str) -> None:
    assert mentions(text, "backend")


@pytest.mark.parametrize(
    "text",
    [
        "the backend is slow",
        "backend-2: you",
        "@backend-2 you",
        "@backends",
        "mail kai@backend",
        "my-backend: no",
        "frontend: tell them",
    ],
)
def test_a_longer_nick_or_a_plain_word_is_no_mention(text: str) -> None:
    assert not mentions(text, "backend")


def test_a_nick_is_never_made_from_the_reserved_word() -> None:
    assert nick_from("Notify") == "agent" and nick_from("@notify!", "user") == "user"
    assert nick_from("notify-me") == "notify-me"  # only the whole word is reserved


@pytest.mark.parametrize(
    "text",
    [
        '{"a": NaN}',
        '{"a": [1, {"b": -Infinity}]}',
        '{"a": 1e999}',
        r'{"a": "x\u0000"}',
        r'{"a": [{"\u0000": 1}]}',
        r'{"a": "\\\u0000"}',
        r'{"a": "\ud800"}',
        r'{"a": {"\udc00": 1}}',
    ],
)
def test_information_the_database_cannot_hold_is_refused(text: str) -> None:
    with pytest.raises(ArcError, match="the information holds"):
        extra_json(text)


def test_information_may_hold_what_only_looks_like_it() -> None:
    assert extra_json(r'{"a": "\\u0000", "NaN": "😀 \u0001"}') == {
        "a": "\\u0000",
        "NaN": "\U0001f600 \x01",
    }
