// The app module of calu's Android client.
//
// minSdk 31 (Android 12) and targetSdk 36 (Android 16): a Samsung Galaxy A36 shipped with
// Android 15 and runs 16 after its first system update.
//
// Libraries, all pinned and none but termlib younger than three days when chosen:
//   org.connectbot:sshlib      the SSH client of ConnectBot (Apache-2.0)
//   org.connectbot:termlib     ConnectBot's terminal, with libvterm (Apache-2.0, libvterm MIT)
//   kotlinx-serialization-json the JSON of the bridge protocol
//   Jetpack Compose            the user interface (versions from the Compose BOM)
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

android {
    namespace = "io.github.kadeng.calu.mobile"
    // 37.1 is the least the Compose libraries accept; it decides only which APIs the
    // compiler knows. The app targets API 36 (targetSdk below).
    compileSdk {
        version = release(37) { minorApiLevel = 1 }
    }

    defaultConfig {
        applicationId = "io.github.kadeng.calu.mobile"
        minSdk = 31
        targetSdk = 36
        versionCode = 5
        versionName = "0.5.0"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    buildFeatures {
        compose = true
        // The app tells the server its version.
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    packaging {
        resources {
            // Licence and version files that several libraries ship under the same name.
            excludes += setOf("META-INF/{AL2.0,LGPL2.1}", "META-INF/versions/9/OSGI-INF/MANIFEST.MF")
        }
        // Compressed in the APK: the terminal's libvterm is there for four kinds of processors.
        jniLibs.useLegacyPackaging = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    // The scripted server, key and notifier that both test layers use.
    sourceSets {
        getByName("test").kotlin.directories.add("src/testShared/java")
        getByName("androidTest").kotlin.directories.add("src/testShared/java")
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.12.00")
    implementation(project(":sessionview"))
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.12.4")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.12.0")
    implementation("org.connectbot:sshlib:2.2.52")
    // One day old when chosen, by the owner's decision of 2026-12-27: older versions lack the fixes for reads
    // and writes outside of libvterm's memory, which the output of a program on the server can reach.
    // Only terminal/Termlib.kt uses the library.
    implementation("org.connectbot:termlib:0.5.1") {
        // It names these two and uses neither.
        exclude(group = "androidx.appcompat")
        exclude(group = "com.google.android.material")
    }

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")

    androidTestImplementation(composeBom)
    androidTestImplementation("androidx.compose.ui:ui-test-junit4")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")
    debugImplementation("androidx.compose.ui:ui-test-manifest")
}
