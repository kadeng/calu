package io.github.kadeng.calu.mobile.terminal

import android.os.Handler
import android.os.Looper
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import kotlinx.coroutines.flow.first
import org.connectbot.terminal.InlineImages
import org.connectbot.terminal.ModifierManager
import org.connectbot.terminal.SelectionController
import org.connectbot.terminal.Terminal
import org.connectbot.terminal.TerminalEmulatorFactory
import org.connectbot.terminal.VTermKey

// This file is the only one that uses the terminal library (org.connectbot:termlib).

/** How many lines are kept that have scrolled out of the screen. */
private const val SCROLLBACK_LINES = 5_000

/** The bits of the modifier keys in libvterm. */
private const val ALT = 2
private const val CTRL = 4

/** The sixteen colours of terminal programs on a dark background: eight, and their bright forms. */
private val DARK_COLOURS = colours(
    0x484F58, 0xFF7B72, 0x3FB950, 0xD29922, 0x58A6FF, 0xBC8CFF, 0x39C5CF, 0xB1BAC4,
    0x6E7681, 0xFFA198, 0x56D364, 0xE3B341, 0x79C0FF, 0xD2A8FF, 0x56D4DD, 0xFFFFFF,
)

/** The same on a light background, dark enough to be read there. */
private val LIGHT_COLOURS = colours(
    0x24292E, 0xCF222E, 0x116329, 0x7D4E00, 0x0969DA, 0x8250DF, 0x1B7C83, 0x6E7781,
    0x57606A, 0xA40E26, 0x1A7F37, 0x633C01, 0x218BFF, 0xA475F9, 0x3192AA, 0x8C959F,
)

/** Opaque colours from their red, green and blue parts. */
private fun colours(vararg rgb: Int): IntArray = IntArray(rgb.size) { rgb[it] or (0xFF shl 24) }

/**
 * The [TerminalDisplay] on ConnectBot's terminal library, which draws the screen that libvterm keeps.
 *
 * What a program on the server asks of the phone is ignored: a write to the clipboard (OSC 52; the library
 * answers no question about its content either), a title, a bell, an image, and a tap on a link.
 *
 * @param send Takes what the terminal sends: typed keys, and its answers to questions of the program.
 * @param resized Takes the terminal's size, first when it is drawn and then after each change.
 */
class TermlibDisplay(send: (ByteArray) -> Unit, resized: (TerminalSize) -> Unit) : TerminalDisplay {
    private val emulator = TerminalEmulatorFactory.create(
        onKeyboardInput = send,
        onResize = { resized(TerminalSize(it.columns, it.rows, it.widthPixels, it.heightPixels)) },
        inlineImages = InlineImages.Off,
        maxScrollbackLines = SCROLLBACK_LINES,
    )

    private val main = Handler(Looper.getMainLooper())

    /** On how many screens the terminal is drawn, and whether it was given up. Of the main thread. */
    private var drawn = 0
    private var givenUp = false

    /** True once the library's memory is freed: it throws if it is used after that. Guarded by this object. */
    private var freed = false

    /** Selects and copies text; null until the terminal was drawn. */
    internal var selection: SelectionController? = null
        private set

    /** Take the next output; it goes nowhere once the display is freed. */
    override fun show(output: ByteArray) = synchronized(this) { if (!freed) emulator.writeInput(output) }

    override fun press(key: TerminalKey, held: Modifiers) = emulator.dispatchKey(bits(held), code(key))

    override fun type(char: Char, held: Modifiers) = emulator.dispatchCharacter(bits(held), char.code)

    override fun paste(text: String) = emulator.pasteText(text)

    override fun close() {
        givenUp = true
        free()
    }

    /** Free the library's memory if the display was given up and no screen draws it any more. */
    private fun free() {
        if (!givenUp || drawn > 0) return
        synchronized(this) {
            if (!freed) emulator.close()
            freed = true
        }
    }

    @Composable
    override fun Content(textSize: Int, keys: StickyKeys, typing: Boolean, onPaste: () -> Unit, modifier: Modifier) {
        // The library's input view belongs to the first emulator it was drawn with, so another one gets a new view.
        key(emulator) {
            DisposableEffect(Unit) {
                drawn++
                onDispose {
                    drawn--
                    // After the library's view has gone, too.
                    main.post(::free)
                }
            }
            val dark = isSystemInDarkTheme()
            val paper = MaterialTheme.colorScheme.surface
            val ink = MaterialTheme.colorScheme.onSurface
            val focus = remember { FocusRequester() }
            // The soft keyboard comes with the first tap and not with the tab: it covers half of the screen.
            var tapped by remember { mutableStateOf(false) }
            LaunchedEffect(dark, paper, ink) {
                emulator.applyColorScheme(if (dark) DARK_COLOURS else LIGHT_COLOURS, ink.toArgb(), paper.toArgb())
            }
            // Whoever comes back to the app may be somebody else. Until a tap, no keyboard opens and no key is typed.
            var left by remember { mutableStateOf(false) }
            val focusManager = LocalFocusManager.current
            LifecycleEventEffect(Lifecycle.Event.ON_PAUSE) {
                left = true
                tapped = false
                focusManager.clearFocus()
            }
            val takesKeys = typing && !left
            // A hardware keyboard types without a tap, once the app's window has the focus.
            val window = LocalWindowInfo.current
            LaunchedEffect(takesKeys) {
                if (!takesKeys) return@LaunchedEffect
                snapshotFlow { window.isWindowFocused }.first { it }
                focus.requestFocus()
            }
            Terminal(
                terminalEmulator = emulator,
                modifier = modifier,
                initialFontSize = textSize.sp,
                backgroundColor = paper,
                foregroundColor = ink,
                keyboardEnabled = takesKeys,
                showSoftKeyboard = tapped,
                focusRequester = focus,
                onTerminalTap = {
                    left = false
                    tapped = true
                },
                modifierManager = remember(keys) { HeldKeys(keys) },
                onSelectionControllerAvailable = { selection = it },
                onPasteRequest = onPaste,
                onInterceptKey = { shortcut(it, onPaste) },
            )
        }
    }

    /**
     * The two shortcuts of terminals on a hardware keyboard: Ctrl+Shift+C copies the selection, and
     * Ctrl+Shift+V pastes.
     *
     * @return True if the event was one of them; it is not typed then.
     */
    private fun shortcut(event: KeyEvent, onPaste: () -> Unit): Boolean {
        if (event.type != KeyEventType.KeyDown || !event.isCtrlPressed || !event.isShiftPressed) return false
        when (event.key) {
            Key.C -> selection?.copySelection()
            Key.V -> onPaste()
            else -> return false
        }
        return true
    }

    /** The library's number of the held keys. */
    private fun bits(held: Modifiers): Int = (if (held.ctrl) CTRL else 0) or (if (held.alt) ALT else 0)

    /** The library's number of a key. */
    private fun code(key: TerminalKey): Int = when (key) {
        TerminalKey.ESCAPE -> VTermKey.ESCAPE
        TerminalKey.TAB -> VTermKey.TAB
        TerminalKey.LEFT -> VTermKey.LEFT
        TerminalKey.UP -> VTermKey.UP
        TerminalKey.DOWN -> VTermKey.DOWN
        TerminalKey.RIGHT -> VTermKey.RIGHT
        TerminalKey.HOME -> VTermKey.HOME
        TerminalKey.END -> VTermKey.END
        TerminalKey.PAGE_UP -> VTermKey.PAGEUP
        TerminalKey.PAGE_DOWN -> VTermKey.PAGEDOWN
    }
}

/** Tells the library which of the [keys] above the soft keyboard are held while it types a key. */
private class HeldKeys(private val keys: StickyKeys) : ModifierManager {
    override fun isCtrlActive(): Boolean = keys.held.value.ctrl

    override fun isAltActive(): Boolean = keys.held.value.alt

    override fun isShiftActive(): Boolean = false

    override fun clearTransients() = keys.release()
}
