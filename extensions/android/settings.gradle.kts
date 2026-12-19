// calu's Android app: the module `app`, and `sessionview`, which compiles the view model of a
// session from the PyCharm plugin's sources. Plugins and libraries come from Google's Maven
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
include(":app", ":sessionview")
