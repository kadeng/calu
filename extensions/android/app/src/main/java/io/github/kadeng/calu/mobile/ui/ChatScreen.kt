package io.github.kadeng.calu.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SmallFloatingActionButton
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Drafts
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.chat.ChatPhase
import io.github.kadeng.calu.mobile.chat.ChatState
import io.github.kadeng.calu.mobile.chat.ChatStatus
import io.github.kadeng.calu.mobile.chat.TranscriptRow
import io.github.kadeng.calu.mobile.chat.TranscriptRows
import io.github.kadeng.calu.mobile.chat.canStop
import io.github.kadeng.calu.mobile.chat.chatStatus
import io.github.kadeng.calu.mobile.chat.sessionId
import io.github.kadeng.calu.mobile.chat.sessionOver
import io.github.kadeng.calu.mobile.chat.stepsWaitingIn
import io.github.kadeng.calu.mobile.chat.takesInput
import io.github.kadeng.calu.mobile.chat.waitingInSubagent
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.MAIN
import io.github.kadeng.calu.state.QueuedView
import io.github.kadeng.calu.state.ToolItem
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.launch

/**
 * The app's own chat with one session, over the whole screen. Usually the chat pane covers it
 * ([WebScreen]). It is there until the pane opens, if `calu web` does not answer, and if the user
 * chooses it in the pane's menu.
 *
 *     ┌──────────────────────────────┐
 *     │ ←  project Web chat  Changes │  the session, where it runs, its chat pane in the web
 *     │                              │  interface, and the way to the review
 *     ├──────────────────────────────┤
 *     │            the user's text ▐ │  the transcript: messages, tool calls with the
 *     │ Claude's answer              │  checkers' decisions, diffs, steps that wait
 *     │ Edit · a.py  +3 −1   ALLOW   │
 *     │ ┌ diff ────────────────────┐ │
 *     ├──────────────────────────────┤
 *     │ ◌ Claude is working…         │  what the session does now
 *     │ ( Reply to Claude…     ) (↑) │  the input; the button stops the turn while Claude
 *     └──────────────────────────────┘  works and the field is empty
 *
 * A tap on a subagent's entry shows that subagent's transcript, without the input; back
 * returns to the main one, and from there to the session list.
 *
 * @param chat The chat's state.
 * @param link The connection to the server, for the line that says it is not online.
 * @param messages Shows the app's one-off messages.
 * @param controller The app's actions.
 * @param canReview Whether the server can show commits and diffs. If so, the main transcript
 *   has the button "Changes", which opens the review, while the session is attached.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatScreen(chat: ChatState, link: Link, messages: SnackbarHostState, controller: Controller, canReview: Boolean = false) {
    // A session the server continued is a new one, with other subagents: back to the main transcript.
    val shown = chat.sessionId
    var agent by rememberSaveable(shown) { mutableStateOf(MAIN) }
    val back = { if (agent != MAIN) agent = MAIN else controller.closeChat() }
    BackHandler(onBack = back)
    val rows = remember(chat.session.id) { TranscriptRows() }
    val entries = remember(chat.view, agent) { rows.of(chat.view, agent) }
    val status = chatStatus(chat)
    val open = takesInput(chat)
    val actions = remember(controller) {
        EntryActions(controller.drafts, controller::decideChat, controller::answerChat) { agent = it }
    }
    // One element for each message that is sent.
    val sends = remember { MutableSharedFlow<Unit>(extraBufferCapacity = 1) }
    // Each transcript keeps its own place in its list: back from a subagent returns to where
    // the main transcript was.
    val places = rememberSaveableStateHolder()
    Scaffold(
        modifier = Modifier.testTag(Tags.CHAT),
        topBar = {
            TopAppBar(
                navigationIcon = {
                    IconButton(onClick = back, modifier = Modifier.testTag(Tags.BACK)) {
                        Icon(painterResource(R.drawable.ic_back), contentDescription = "Back")
                    }
                },
                title = {
                    Column {
                        Text(
                            if (agent == MAIN) {
                                sessionTitle(chat.session)
                            } else {
                                neutraliseBidi(chat.view.subagents[agent]?.description ?: "Subagent")
                            },
                            style = MaterialTheme.typography.titleMedium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            if (agent == MAIN) chat.session.where else "Subagent of ${sessionTitle(chat.session)}",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.StartEllipsis,
                        )
                    }
                },
                actions = {
                    // A new session has no id, and so no page, until the server has started it.
                    if (agent == MAIN && shown.isNotEmpty()) {
                        TextButton(
                            onClick = controller::openPane,
                            // The pane would continue an ended session, which nobody asked for here.
                            enabled = link is Link.Online && !sessionOver(chat.view),
                            modifier = Modifier.testTag(Tags.OPEN_PANE),
                        ) { Text("Web chat") }
                    }
                    // The review needs the attached session: it reads that session's directory.
                    if (canReview && agent == MAIN && chat.phase == ChatPhase.Attached) {
                        TextButton(onClick = controller::openReview, modifier = Modifier.testTag(Tags.OPEN_REVIEW)) {
                            Text("Changes")
                        }
                    }
                },
            )
        },
        snackbarHost = { SnackbarHost(messages) },
        bottomBar = {
            Column(Modifier.navigationBarsPadding().imePadding()) {
                StatusLine(status, waitsHere = stepsWaitingIn(chat.view, agent) > 0, inMain = agent == MAIN, controller::retryChat)
                if (agent == MAIN) {
                    Composer(
                        chat,
                        open,
                        controller.drafts,
                        onSend = {
                            controller.sendChat(it)
                            sends.tryEmit(Unit)
                        },
                        onStop = controller::interruptChat,
                        onTakeUnsent = controller::takeUnsentChat,
                    )
                }
            }
        },
    ) { inner ->
        Column(Modifier.fillMaxSize().padding(inner)) {
            if (link !is Link.Online) OfflineLine(link, controller)
            // The place belongs to a transcript of one session: a session the server continued
            // starts at its end and follows it.
            places.SaveableStateProvider("$shown/$agent") {
                Transcript(
                    entries,
                    queue = if (agent == MAIN) chat.view.queue else emptyList(),
                    chat = chat,
                    canDecide = open,
                    actions = actions,
                    sends = sends,
                    modifier = Modifier.weight(1f),
                )
            }
        }
    }
}

/**
 * The entries of a transcript, oldest first, and below them the messages that wait for Claude.
 *
 * The list stays at its end while entries arrive, as long as the user has not scrolled away
 * from it. After the user scrolled up, a button at the lower edge returns to the end, and so
 * does sending a message.
 *
 * While the card of a step that waits is on screen, the list does not move by itself: a new
 * entry would push that step's Deny and Allow away, and those of the next step under the
 * finger. The button at the lower edge shows that more arrived. When that step is decided
 * and another one waits further down, the list goes to that one and not past it to the end.
 * A chat that opens with steps waiting shows the oldest of them.
 *
 * @param sends Has an element for each message the user sends.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Transcript(
    entries: List<TranscriptRow>,
    queue: List<QueuedView>,
    chat: ChatState,
    canDecide: Boolean,
    actions: EntryActions,
    sends: Flow<Unit>,
    modifier: Modifier = Modifier,
) {
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    var follow by rememberSaveable { mutableStateOf(true) }
    val end = entries.size + queue.size
    val newest = entries.lastOrNull()
    // Changes when the newest entry grows or gets its diff, so that the list follows it too.
    // A long transcript drops its oldest entry for each new one and keeps its size, so the
    // newest entry's id tells that one arrived.
    val grown = (newest?.row?.text?.length ?: 0) + (newest?.row?.detail?.length ?: 0) +
        ((newest?.item as? ToolItem)?.let { chat.diffs[it.toolUseId]?.size } ?: 0)
    val ended = sessionOver(chat.view)
    // The steps that wait in this transcript: entry id -> its place in the list. While the
    // card of one of them is on screen the list holds still.
    val waiting by rememberUpdatedState(
        remember(entries, ended) {
            entries.withIndex()
                .filter { it.value.row.escalation?.status == EscalationStatus.OPEN && !ended }
                .associate { it.value.item.id to it.index }
        },
    )
    val held by remember { derivedStateOf { list.layoutInfo.visibleItemsInfo.any { it.key in waiting } } }
    val more by remember { derivedStateOf { held && list.canScrollForward } }
    val last by rememberUpdatedState(end)

    /**
     * Where a list that follows goes: to the next step that waits, counted from what is on
     * screen, and to the end if none waits there. A step the user scrolled past is not gone
     * back to.
     */
    fun goal(): Int = waiting.values.filter { it >= list.firstVisibleItemIndex }.minOrNull() ?: last

    // Where the list's own last scroll left it: first visible entry and its offset.
    val placed = remember { arrayOfNulls<Pair<Int, Int>>(1) }

    /** Scroll to [index] as the list's own doing, which does not count as the user leaving the end. */
    suspend fun go(index: Int, animated: Boolean = false) {
        if (animated) list.animateScrollToItem(index) else list.scrollToItem(index)
        placed[0] = list.firstVisibleItemIndex to list.firstVisibleItemScrollOffset
    }
    LaunchedEffect(list) {
        // The end of a scroll says where the list was left. At its end it follows again.
        // Elsewhere it stops following, unless it is where its own scroll put it: a scroll
        // to a waiting step, or one to an end that has moved on meanwhile. A list that was
        // just put back where it was has not been laid out yet, so only a scroll that ended
        // counts.
        var scrolling = false
        snapshotFlow { list.isScrollInProgress }.collect { now ->
            if (scrolling && !now) {
                val here = list.firstVisibleItemIndex to list.firstVisibleItemScrollOffset
                if (!list.canScrollForward) follow = true else if (here != placed[0]) follow = false
            }
            scrolling = now
        }
    }
    LaunchedEffect(end, newest?.item?.id, grown, waiting) {
        if (follow && !held && end > 0) go(goal())
    }
    LaunchedEffect(sends) {
        sends.collect {
            follow = true
            go(last)
        }
    }
    // The keyboard makes the list shorter: its end stays in view then, as in any chat.
    LaunchedEffect(list) {
        snapshotFlow { list.layoutInfo.viewportSize.height }.collect {
            if (follow && !held && last > 0) go(goal())
        }
    }
    Box(modifier.fillMaxWidth()) {
        if (end == 0) {
            Text(
                if (chat.phase == ChatPhase.Attached) "Nothing was said here yet." else "",
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodyLarge,
                modifier = Modifier.align(Alignment.Center),
            )
        }
        LazyColumn(
            Modifier.fillMaxSize().testTag(Tags.TRANSCRIPT),
            state = list,
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            items(entries, key = { it.item.id }) { entry ->
                val diffs = (entry.item as? ToolItem)?.let { chat.diffs[it.toolUseId] }.orEmpty()
                TranscriptEntry(entry, diffs, canDecide, ended, actions, waitingInSubagent(chat.view, entry.tool))
            }
            items(queue, key = { "queued-${it.id}" }) { QueuedMessage(it.text) }
            item(key = "end") { Spacer(Modifier.height(1.dp)) }
        }
        // Not while the keyboard is open: the list is short then, and the button would cover it.
        if ((!follow || more) && !WindowInsets.isImeVisible) {
            SmallFloatingActionButton(
                onClick = {
                    follow = true
                    scope.launch { go(end, animated = true) }
                },
                modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 8.dp).testTag(Tags.TO_END),
            ) {
                Icon(painterResource(R.drawable.ic_expand), contentDescription = "To the newest message")
            }
        }
    }
}

/**
 * The line above the input: what the session does now, and the button that helps if something
 * went wrong.
 *
 * @param waitsHere True if a step waits for the user in the transcript on screen. If one
 *   waits elsewhere, the line says where to look.
 * @param inMain True if the transcript on screen is the main one.
 */
@Composable
private fun StatusLine(status: ChatStatus, waitsHere: Boolean, inMain: Boolean, onRetry: () -> Unit) {
    val (text, busy, action) = when (status) {
        ChatStatus.Idle, ChatStatus.Offline -> return
        ChatStatus.Opening -> Triple("Opening the session…", true, null)
        ChatStatus.Working -> Triple("Claude is working…", true, null)
        ChatStatus.WaitsForYou -> Triple(
            when {
                waitsHere -> "Claude waits for you."
                inMain -> "A step of a subagent waits for you."
                else -> "A step waits for you in another transcript."
            },
            false,
            null,
        )
        ChatStatus.Reconnecting -> Triple("The server is connecting to the session again…", true, null)
        ChatStatus.Lost -> Triple("The server lost its connection to the session.", false, "Attach again")
        ChatStatus.Ended -> Triple("This session has ended. The server can continue the conversation.", false, "Continue")
        is ChatStatus.Failed -> Triple(status.message, false, "Try again")
    }
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (busy) CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 2.dp)
        Text(
            text,
            color = if (status is ChatStatus.Failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.labelMedium,
            maxLines = 4,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).padding(vertical = 6.dp).testTag(Tags.CHAT_STATUS),
        )
        if (action != null) TextButton(onClick = onRetry, modifier = Modifier.testTag(Tags.CHAT_RETRY)) { Text(action) }
    }
}

/**
 * What the input field holds after a message came back.
 *
 * @param typed What the field holds now: what the user typed since the message was sent.
 * @param unsent The message the session did not take.
 * @return [unsent] and, unless [typed] is blank, the typed text on a new line below it. The
 *   cursor or selection stays where it was in the typed text; without one the cursor is at the end.
 */
internal fun withUnsent(typed: TextFieldValue, unsent: String): TextFieldValue {
    if (typed.text.isBlank()) return TextFieldValue(unsent, TextRange(unsent.length))
    val above = "$unsent\n"
    val selection = TextRange(above.length + typed.selection.start, above.length + typed.selection.end)
    return TextFieldValue(above + typed.text, selection)
}

/**
 * The input: a field that grows to six lines, and one round button. The button sends the
 * text; while Claude works and the field is empty it stops the turn instead. It does not
 * while a step waits for the user: that turn ends by denying the step. A sent text
 * leaves the field at once and comes back if the session did not take it, above what was
 * typed meanwhile ([withUnsent]). The keyboard's enter key makes a new line and sends nothing.
 *
 * What is typed is kept in [drafts] under the session's id until it is sent. A session that is
 * not started yet has no id, and nothing is kept for it.
 *
 * @param enabled False while the session takes no message.
 * @param onTakeUnsent Tells the chat that the field took [ChatState.unsent] back.
 */
@Composable
private fun Composer(
    chat: ChatState,
    enabled: Boolean,
    drafts: Drafts,
    onSend: (String) -> Unit,
    onStop: () -> Unit,
    onTakeUnsent: () -> Unit,
) {
    val id = chat.sessionId
    var input by remember(chat.session.id) {
        val draft = drafts.messages[id].orEmpty()
        mutableStateOf(TextFieldValue(draft, TextRange(draft.length)))
    }

    /** Put [value] into the field and into the drafts. */
    fun type(value: TextFieldValue) {
        input = value
        if (value.text.isEmpty()) drafts.messages -= id else if (id.isNotEmpty()) drafts.messages[id] = value.text
    }
    // The session got its id, or was continued as another one: the text goes with the chat.
    LaunchedEffect(id) { if (input.text.isNotEmpty()) type(input) }
    LaunchedEffect(chat.unsent) {
        val unsent = chat.unsent ?: return@LaunchedEffect
        type(withUnsent(input, unsent))
        onTakeUnsent()
    }
    val working = canStop(chat)
    Row(
        Modifier.fillMaxWidth().padding(start = 12.dp, end = 8.dp, top = 4.dp, bottom = 8.dp),
        verticalAlignment = Alignment.Bottom,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        OutlinedTextField(
            input, ::type,
            placeholder = { Text("Reply to Claude…") },
            shape = RoundedCornerShape(24.dp),
            maxLines = 6,
            modifier = Modifier.weight(1f).testTag(Tags.CHAT_INPUT),
        )
        if (working && input.text.isBlank()) {
            FilledIconButton(
                onClick = onStop,
                enabled = enabled,
                colors = IconButtonDefaults.filledIconButtonColors(containerColor = MaterialTheme.colorScheme.error),
                modifier = Modifier.padding(bottom = 4.dp).testTag(Tags.CHAT_STOP),
            ) { Icon(painterResource(R.drawable.ic_stop), contentDescription = "Stop Claude") }
        } else {
            FilledIconButton(
                onClick = {
                    onSend(input.text)
                    // Also what was typed before the session was continued as another one.
                    drafts.messages -= chat.session.id
                    type(TextFieldValue())
                },
                enabled = enabled && input.text.isNotBlank() && !chat.sending,
                modifier = Modifier.padding(bottom = 4.dp).testTag(Tags.CHAT_SEND),
            ) { Icon(painterResource(R.drawable.ic_send), contentDescription = "Send") }
        }
    }
}
