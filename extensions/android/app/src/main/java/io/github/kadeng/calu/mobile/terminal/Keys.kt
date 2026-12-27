package io.github.kadeng.calu.mobile.terminal

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update

/** The keys above the soft keyboard that stand for no character. */
enum class TerminalKey { ESCAPE, TAB, LEFT, UP, DOWN, RIGHT, HOME, END, PAGE_UP, PAGE_DOWN }

/**
 * Which modifier keys count as held for the next key.
 *
 * @property ctrl The Ctrl key.
 * @property alt The Alt key.
 */
data class Modifiers(val ctrl: Boolean = false, val alt: Boolean = false)

/**
 * The Ctrl and Alt keys above the soft keyboard. A tap holds the key for the next key or character,
 * wherever that is typed; a second tap releases it.
 */
class StickyKeys {
    private val current = MutableStateFlow(Modifiers())

    /** The keys that are held now. */
    val held: StateFlow<Modifiers> = current

    /** Hold the Ctrl key, or release it. */
    fun toggleCtrl() = current.update { it.copy(ctrl = !it.ctrl) }

    /** Hold the Alt key, or release it. */
    fun toggleAlt() = current.update { it.copy(alt = !it.alt) }

    /** Release both keys: the next key was typed. */
    fun release() {
        current.value = Modifiers()
    }

    /** Return the keys that are held and release them. */
    fun take(): Modifiers = current.value.also { release() }
}
