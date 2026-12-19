// Versions are pinned, and none was younger than three days when it was chosen
// (agent/records/PLAN.md D279, Q7): the Android Gradle Plugin 9.5.3 of 2026-11-25 and
// Kotlin 2.4.21. The Android Gradle Plugin compiles Kotlin itself ("built-in Kotlin"); the
// Kotlin Android plugin is named here only to fix the Kotlin version the two compiler
// plugins below belong to. The Kotlin JVM plugin compiles the module `sessionview`, which is
// plain Kotlin.
plugins {
    id("com.android.application") version "9.5.3" apply false
    id("org.jetbrains.kotlin.android") version "2.4.21" apply false
    id("org.jetbrains.kotlin.jvm") version "2.4.21" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.4.21" apply false
    id("org.jetbrains.kotlin.plugin.serialization") version "2.4.21" apply false
}
