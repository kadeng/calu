package io.github.kadeng.calu.mobile

import android.view.View
import android.view.ViewGroup
import android.webkit.WebView
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.junit4.ComposeTestRule
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit

/** The activity on screen, or null. Called on the main thread. */
fun activityOnScreen(): ComponentActivity? =
    ActivityLifecycleMonitorRegistry.getInstance().getActivitiesInStage(Stage.RESUMED).firstOrNull() as? ComponentActivity

/** Press Android's back in the activity on screen. */
fun pressBack() = InstrumentationRegistry.getInstrumentation().runOnMainSync {
    activityOnScreen()!!.onBackPressedDispatcher.onBackPressed()
}

/** Run JavaScript in the app's web view and return its value as JSON; "null" while there is no web view. */
fun inPage(script: String): String {
    val value = CompletableFuture<String>()
    InstrumentationRegistry.getInstrumentation().runOnMainSync {
        val view = activityOnScreen()?.window?.decorView?.let(::webViewIn)
        if (view == null) value.complete("null") else view.evaluateJavascript(script) { value.complete(it) }
    }
    return value.get(30, TimeUnit.SECONDS)
}

/**
 * Wait up to 30 seconds until [condition], a JavaScript expression, is true in the app's web view. If it does
 * not become true, the failure message shows the page's address and the beginning of its text.
 */
fun ComposeTestRule.waitForPage(condition: String) {
    val end = System.nanoTime() + TimeUnit.SECONDS.toNanos(30)
    while (inPage(condition) != "true") {
        if (System.nanoTime() > end) {
            throw AssertionError("$condition is not true on ${inPage("location.href + ' ' + document.body.innerText.slice(0, 600)")}")
        }
        Thread.sleep(50)
        // The screens around the web view are drawn only when the rule is asked.
        waitForIdle()
    }
}

/** The first web view in a tree of views, or null. */
private fun webViewIn(view: View): WebView? = when (view) {
    is WebView -> view
    is ViewGroup -> (0 until view.childCount).firstNotNullOfOrNull { webViewIn(view.getChildAt(it)) }
    else -> null
}
