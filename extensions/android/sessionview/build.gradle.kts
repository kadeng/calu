// The view model of one calu session: the transcript, the tool calls with the checkers'
// decisions and the escalations, built from the session's events.
//
// Plain Kotlin on kotlinx-serialization (no Android dependencies):
//
//   json/**                 defensive readers of JSON values
//   state/**                ViewState and its reducer (applyEvent, applyAttach, applyHistory)
//   chat/Rows.kt            one row per transcript item: title, text, decision chip, detail
//   logic/ChatModel.kt      the texts of a row (tool heads, decision chips, turn labels)
//   logic/ServerLoss.kt     why the link to a session was lost
//   logic/Bidi.kt           bidirectional control characters made visible
//   logic/Activity.kt       what a session does now, in a word
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.kotlin.plugin.serialization")
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    api("org.jetbrains.kotlinx:kotlinx-serialization-json:1.12.0")

    testImplementation("org.junit.jupiter:junit-jupiter:5.14.4")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher:1.14.4")
}

tasks.test {
    useJUnitPlatform()
}
