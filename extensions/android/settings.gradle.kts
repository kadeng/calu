// calu's Android app: one module, `app`. Plugins and libraries come from Google's Maven
// repository and Maven Central only.
pluginManagement {
    repositories {
        google()
        mavenCentral()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "calu-android"
include(":app")
