package io.github.kadeng.calu.mobile

import android.view.WindowInsets
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.terminal.TermlibDisplay

/**
 * The text of the terminal's screen with its scrollback; "" if no terminal is drawn. The library gives it
 * away only as a copied selection, so this replaces the content of the device's clipboard. It is not
 * called on the main thread.
 */
fun terminalText(controller: Controller): String {
    var text = ""
    InstrumentationRegistry.getInstrumentation().runOnMainSync {
        val display = controller.terminal.state.value.display as? TermlibDisplay
        text = display?.selection?.run {
            selectAll()
            copySelection()
        }.orEmpty()
    }
    return text
}

/** Whether the soft keyboard is on the screen. It is not called on the main thread. */
fun keyboardIsOpen(): Boolean {
    var open = false
    InstrumentationRegistry.getInstrumentation().runOnMainSync {
        open = activityOnScreen()?.window?.decorView?.rootWindowInsets?.isVisible(WindowInsets.Type.ime()) == true
    }
    return open
}
