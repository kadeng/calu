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
        // A row of dashes that is no separator, because one cell holds text, stays.
        assertEquals(listOf(listOf("-", "x")), tableRows("| - | x |"))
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
}
