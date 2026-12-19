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
 * Builds the rows of a transcript and keeps the ones whose entry did not change.
 *
 * The view model is replaced with every event of the session, and a transcript has up to a
 * thousand entries. Building every row again for each event would cost more than the event
 * changes: a row is built from its entry and, for a tool call or an escalation, from that
 * object in the view model. The reducer keeps the objects it does not change, so a row is
 * built again only when one of its objects is another one than last time.
 */
class TranscriptRows {
    private class Kept(val item: Item, val tool: ToolView?, val escalation: EscalationView?, val row: TranscriptRow)

    private val kept = HashMap<Int, Kept>()

    /**
     * Build the rows of one agent's transcript.
     *
     * @param view The session's view model.
     * @param tab "main" or a subagent's id.
     * @return One row per entry, oldest first; empty for an unknown tab. Equal to building
     *   every row anew from [view].
     */
    fun of(view: ViewState, tab: String): List<TranscriptRow> {
        val items = view.items[tab].orEmpty()
        val rows = items.map { item ->
            val tool = (item as? ToolItem)?.let { view.tools[it.toolUseId] }
            val escalation = (item as? EscalationItem)?.let { view.escalations[it.escalationKey] }
            val before = kept[item.id]
            if (before != null && before.item === item && before.tool === tool && before.escalation === escalation) {
                before.row
            } else {
                TranscriptRow(item, rowOf(view, item), tool).also { kept[item.id] = Kept(item, tool, escalation, it) }
            }
        }
        // Entries of a transcript that was replaced would stay for good otherwise.
        if (kept.size > 2 * items.size + 64) kept.keys.retainAll(items.mapTo(HashSet()) { it.id })
        return rows
    }
}
