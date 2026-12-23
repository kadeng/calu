package io.github.kadeng.calu.mobile.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class MarkdownTest {
    @Test
    fun aTextIsSplitIntoHeadingsCodeAndParagraphs() {
        val text = """
            # Turn 4

            The user asked for a fix.
            It took two steps.

            ```bash
            git status
            # not a heading

            git diff
            ```
            ### Result
            Done.
        """.trimIndent()
        assertEquals(
            listOf(
                Block.Heading(1, "Turn 4"),
                Block.Paragraph("The user asked for a fix.\nIt took two steps."),
                Block.Code("git status\n# not a heading\n\ngit diff"),
                Block.Heading(3, "Result"),
                Block.Paragraph("Done."),
            ),
            blocks(text),
        )
    }

    @Test
    fun nestedFenceIsKept() {
        val text = "````\n```\ninner\n```\n````\nafter"
        assertEquals(listOf(Block.Code("```\ninner\n```"), Block.Paragraph("after")), blocks(text))
    }

    @Test
    fun aTildeFenceIsNotClosedByBackticks() {
        assertEquals(listOf(Block.Code("a\n```\nb")), blocks("~~~\na\n```\nb\n~~~"))
    }

    @Test
    fun anUnclosedFenceRunsToTheEnd() {
        assertEquals(
            listOf(Block.Paragraph("before"), Block.Code("x = 1\ny = 2")),
            blocks("before\n```python\nx = 1\ny = 2"),
        )
    }

    @Test
    fun aHashWithoutASpaceIsNoHeading() {
        assertEquals(listOf(Block.Paragraph("#123 is the ticket")), blocks("#123 is the ticket"))
    }

    @Test
    fun emptyLinesAloneGiveNoBlock() {
        assertEquals(emptyList<Block>(), blocks("\n\n  \n"))
    }

    @Test
    fun aParagraphIsSplitIntoPlainCodeAndBoldPieces() {
        assertEquals(
            listOf(
                Span("Run "),
                Span("git push", code = true),
                Span(" only on "),
                Span("main", bold = true),
                Span("."),
            ),
            spans("Run `git push` only on **main**."),
        )
    }

    @Test
    fun unpairedMarkIsPlainText() {
        assertEquals(listOf(Span("a ` b ** c")), spans("a ` b ** c"))
        assertEquals(listOf(Span("empty `` and ****")), spans("empty `` and ****"))
        assertEquals(listOf(Span("2 * 3 * 4")), spans("2 * 3 * 4"))
        assertEquals(emptyList<Span>(), spans(""))
    }

    @Test
    fun listsQuotesTablesAndRulesAreBlocksOfTheirOwn() {
        val text = """
            Steps:
            - first
              goes on here
              - nested
            2) second
            > quoted
            > twice
            | a | b |
            |---|---|
            ---
            after
        """.trimIndent()
        assertEquals(
            listOf(
                Block.Paragraph("Steps:"),
                Block.ListItem("•", 0, "first goes on here"),
                Block.ListItem("•", 1, "nested"),
                Block.ListItem("2.", 0, "second"),
                Block.Quote("quoted\ntwice"),
                Block.Table("| a | b |\n|---|---|"),
                Block.Rule,
                Block.Paragraph("after"),
            ),
            blocks(text),
        )
    }

    @Test
    fun aTablesRowsAreItsCellsWithoutTheLineOfDashes() {
        assertEquals(
            listOf(listOf("file", "change"), listOf("`a.py`", "the greeting"), listOf("b.py", "")),
            tableRows("| file | change |\n|:---|---:|\n| `a.py` | the greeting |\n| b.py | |"),
        )
        // Only the second line is the line of dashes; a later row of dashes is a row.
        assertEquals(
            listOf(listOf("a", "b"), listOf("-", "-"), listOf("-", "x")),
            tableRows("| a | b |\n|---|---|\n| - | - |\n| - | x |"),
        )
    }

    @Test
    fun linesThatStartWithABarAreATableOnlyWithTheLineOfDashes() {
        // Text is shown as written unless it is a table for certain: nothing of it is dropped.
        assertEquals(
            listOf(Block.Paragraph("| tee out.log\n| - | - |")),
            blocks("| tee out.log\n| - | - |"),
        )
        assertEquals(
            listOf(Block.Paragraph("| a | b |\n| 1 | x |")),
            blocks("| a | b |\n| 1 | x |"),
        )
        assertEquals(
            listOf(Block.Table("| a | b |\n|:--|--:|\n| 1 | 2 |"), Block.Paragraph("after")),
            blocks("| a | b |\n|:--|--:|\n| 1 | 2 |\nafter"),
        )
    }

    @Test
    fun codeInsideALineIsNoFenceEvenWithThreeBackticks() {
        // A fence here would swallow every line after it.
        assertEquals(
            listOf(Block.Paragraph("```rm -rf /``` is what it runs\nand this line stays")),
            blocks("```rm -rf /``` is what it runs\nand this line stays"),
        )
        // A fence with a language is one.
        assertEquals(listOf(Block.Code("x = 1")), blocks("```python\nx = 1\n```"))
    }

    @Test
    fun aLinkShowsItsAddress() {
        val none = androidx.compose.ui.graphics.Color.Unspecified
        // The app opens no link, so the text must not stand in for an address it hides.
        assertEquals(
            "See the docs (https://example.org/a_b) now.",
            styled("See [the docs](https://example.org/a_b) now.", none, none).text,
        )
        assertEquals("https://example.org", styled("[https://example.org](https://example.org)", none, none).text)
        assertEquals("plain", styled("[plain]()", none, none).text)
    }

    @Test
    fun anIndentedLineAfterAnEmptyLineDoesNotContinueAListItem() {
        assertEquals(
            listOf(Block.ListItem("•", 0, "item"), Block.Paragraph("  apart")),
            blocks("- item\n\n  apart"),
        )
    }

    @Test
    fun italicAndLinksArePiecesOfTheirOwn() {
        assertEquals(
            listOf(
                Span("See "),
                Span("the docs", link = "https://example.org/a_b"),
                Span(", "),
                Span("really", italic = true),
                Span(" and "),
                Span("truly", italic = true),
                Span("."),
            ),
            spans("See [the docs](https://example.org/a_b), *really* and _truly_."),
        )
    }

    @Test
    fun underscoresInsideANameAndBracketsWithoutAnAddressMarkNothing() {
        assertEquals(listOf(Span("call snake_case_name and other_name now")), spans("call snake_case_name and other_name now"))
        assertEquals(listOf(Span("items[0] and [x] (y)")), spans("items[0] and [x] (y)"))
    }

    @Test
    fun codeKeepsItsMarks() {
        assertEquals(listOf(Span("a **b** c", code = true)), spans("`a **b** c`"))
    }

    @Test
    fun aMarkThatCannotCloseDoesNotEndTheSearchForTheOneThatDoes() {
        assertEquals(listOf(Span("snake_case", italic = true)), spans("_snake_case_"))
        assertEquals(listOf(Span("2 * 3", italic = true)), spans("*2 * 3*"))
        assertEquals(
            listOf(Span("Set "), Span("a_b and c_d", italic = true), Span(", then x_y.")),
            spans("Set _a_b and c_d_, then x_y."),
        )
        // No later mark closes either, so everything stays as written.
        assertEquals(listOf(Span("_snake_case is private")), spans("_snake_case is private"))
        assertEquals(listOf(Span("*2 * 3")), spans("*2 * 3"))
    }

    @Test
    fun aMarkThatNothingClosesTakesNoPartnerFromALaterPiece() {
        assertEquals(
            listOf(Span("Files *.py and "), Span("all", italic = true), Span(" tests")),
            spans("Files *.py and *all* tests"),
        )
        assertEquals(
            listOf(Span("Pass *args, then "), Span("always", italic = true), Span(" check it")),
            spans("Pass *args, then *always* check it"),
        )
        assertEquals(
            listOf(Span("The private _helper calls "), Span("other", italic = true), Span(" here")),
            spans("The private _helper calls _other_ here"),
        )
        assertEquals(
            listOf(Span("Rename _foo, _bar and "), Span("baz", italic = true), Span(".")),
            spans("Rename _foo, _bar and _baz_."),
        )
        // An open mark after the piece, and one of the other kind before it, change nothing.
        assertEquals(
            listOf(Span("The _helper takes "), Span("all", italic = true), Span(" of *args")),
            spans("The _helper takes *all* of *args"),
        )
    }

    @Test
    fun aPieceInsideAnItalicOneDoesNotEndIt() {
        assertEquals(
            listOf(Span("a *b* c", italic = true), Span(" d")),
            spans("*a *b* c* d"),
        )
    }

    @Test
    fun theMarksOfALinkDoNotEndItalicText() {
        assertEquals(
            listOf(Span("_foo in "), Span("x", link = "a_/b"), Span(" now")),
            spans("_foo in [x](a_/b) now"),
        )
        assertEquals(listOf(Span("see [x](a_/b) now", italic = true)), spans("_see [x](a_/b) now_"))
    }

    @Test
    fun boldMarksAndCodeDoNotEndItalicText() {
        assertEquals(
            listOf(Span("*args and "), Span("kwargs", bold = true)),
            spans("*args and **kwargs**"),
        )
        assertEquals(listOf(Span("a **b** c", italic = true)), spans("*a **b** c*"))
        assertEquals(
            listOf(Span("_helper calls "), Span("other_", code = true)),
            spans("_helper calls `other_`"),
        )
    }

    @Test
    fun twoUnderscoresOnEachSideKeepTheOuterOnes() {
        assertEquals(listOf(Span("_"), Span("init", italic = true), Span("_")), spans("__init__"))
    }

    @Test(timeout = 10_000)
    fun manyMarksThatNothingClosesTakeNoLongTime() {
        // The agent writes this text, so it must not be able to hold up the screen.
        for (piece in listOf("*a ", "_a ", "_a `")) {
            val text = piece.repeat(100_000)
            assertEquals(text.count { it != '`' }, spans(text).sumOf { it.text.length })
        }
    }
}
