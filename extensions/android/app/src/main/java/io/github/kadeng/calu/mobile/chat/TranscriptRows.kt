package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.chat.RowModel
import io.github.kadeng.calu.chat.rowOf
import io.github.kadeng.calu.state.EscalationItem
import io.github.kadeng.calu.state.EscalationView
import io.github.kadeng.calu.state.Item
import io.github.kadeng.calu.state.ToolItem
import io.github.kadeng.calu.state.ToolView
import io.github.kadeng.calu.state.ViewState

/**
 * One entry of a transcript, ready to draw.
 *
 * @property item The entry in the view model.
 * @property row Its texts: title, text, decision chip, detail.
 * @property tool The tool call of a tool entry; null for every other entry.
 */
data class TranscriptRow(val item: Item, val row: RowModel, val tool: ToolView?)

/**
 * Builds the rows of a session's transcripts and keeps the ones whose entry did not change.
 *
 * The view model is replaced with every event of the session, and a transcript has up to a
 * thousand entries. Building every row again for each event would cost more than the event
 * changes: a row is built from its entry and, for a tool call or an escalation, from that
 * object in the view model. The reducer keeps the objects it does not change, so a row is
 * built again only when one of its objects is another one than last time.
 *
 * The rows are kept per transcript, so that a look into a subagent's transcript does not
 * cost the rows of the main one.
 */
class TranscriptRows {
    private class Kept(val item: Item, val tool: ToolView?, val escalation: EscalationView?, val row: TranscriptRow)

    /** Per transcript ("main" or a subagent's id): its kept rows by entry id. */
    private val kept = HashMap<String, HashMap<Int, Kept>>()

    /**
     * Build the rows of one agent's transcript.
     *
     * @param view The session's view model.
     * @param tab "main" or a subagent's id.
     * @return One row per entry, oldest first; empty for an unknown tab. Equal to building
     *   every row anew from [view].
     */
    fun of(view: ViewState, tab: String): List<TranscriptRow> {
        // The rows of a transcript the session no longer has would stay for good otherwise.
        kept.keys.retainAll(view.items.keys)
        val items = view.items[tab] ?: return emptyList()
        val before = kept.getOrPut(tab) { HashMap() }
        val rows = items.map { item ->
            val tool = (item as? ToolItem)?.let { view.tools[it.toolUseId] }
            val escalation = (item as? EscalationItem)?.let { view.escalations[it.escalationKey] }
            val same = before[item.id]
            if (same != null && same.item === item && same.tool === tool && same.escalation === escalation) {
                same.row
            } else {
                TranscriptRow(item, rowOf(view, item), tool).also { before[item.id] = Kept(item, tool, escalation, it) }
            }
        }
        // And so would the entries a long transcript dropped at its beginning.
        if (before.size > 2 * items.size + 64) before.keys.retainAll(items.mapTo(HashSet()) { it.id })
        return rows
    }
}
