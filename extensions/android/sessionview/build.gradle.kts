// The view model of one calu session: the transcript, the tool calls with the checkers'
// decisions and the escalations, built from the session's events.
//
// The module has no source of its own. It compiles files of the PyCharm plugin's shared
// module (`extensions/jetbrains/shared`), which are plain Kotlin on kotlinx-serialization and
// use nothing of the IDE:
//
//   json/**                 defensive readers of JSON values
//   state/**                ViewState and its reducer (applyEvent, applyAttach, applyHistory)
//   chat/Rows.kt            one row per transcript item: title, text, decision chip, detail
//   logic/ChatModel.kt      the texts of a row (tool heads, decision chips, turn labels)
//   logic/ServerLoss.kt     why the link to a session was lost
//   logic/Bidi.kt           bidirectional control characters made visible
//   logic/Activity.kt       what a session does now, in a word
//
// So the phone and the IDE show a session from the same reducer, and its tests are those of
// the PyCharm plugin (`extensions/jetbrains/shared/src/test`). A file added to this list must
// not import anything outside it; the compiler says so if one does.
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.kotlin.plugin.serialization")
}

val shared = "../../jetbrains/shared/src/main/kotlin"
val pkg = "io/github/kadeng/calu"

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
    sourceSets.named("main") {
        kotlin.setSrcDirs(listOf(shared))
        kotlin.include(
            "$pkg/json/**",
            "$pkg/state/**",
            "$pkg/chat/Rows.kt",
            "$pkg/logic/ChatModel.kt",
            "$pkg/logic/ServerLoss.kt",
            "$pkg/logic/Bidi.kt",
            "$pkg/logic/Activity.kt",
        )
    }
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    api("org.jetbrains.kotlinx:kotlinx-serialization-json:1.12.0")
}
