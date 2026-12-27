package io.github.kadeng.calu.mobile

import android.view.WindowInsets
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.junit4.ComposeTestRule
import androidx.compose.ui.test.performTextInput
import androidx.test.platform.app.InstrumentationRegistry

/**
 * Write [text] into [field] and wait until the keyboard that opens for it has moved the screen.
 *
 * A test's tap goes to the place its target had when the test looked for it. The keyboard
 * opens some time after a field got the focus and moves the buttons by its height. A tap on
 * the way at that moment arrives where the button no longer is.
 */
fun ComposeTestRule.type(field: SemanticsNodeInteraction, text: String) {
    field.performTextInput(text)
    awaitKeyboard()
}

/** Wait until the keyboard is open and the screen is at rest, at most 5 seconds: a device can have a keyboard of keys. */
fun ComposeTestRule.awaitKeyboard() {
    val end = System.nanoTime() + 5_000_000_000
    var rounds = 0
    while (rounds < 3 && System.nanoTime() < end) {
        Thread.sleep(50)
        waitForIdle()
        var open = false
        InstrumentationRegistry.getInstrumentation().runOnMainSync {
            open = activityOnScreen()?.window?.decorView?.rootWindowInsets?.isVisible(WindowInsets.Type.ime()) == true
        }
        rounds = if (open) rounds + 1 else 0
    }
}
