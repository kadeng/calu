package io.github.kadeng.calu.frontend

import com.intellij.openapi.project.Project
import com.intellij.openapi.startup.ProjectActivity

/**
 * Starts the chat's connection when a project opens, so that the status bar count and the
 * notifications about waiting steps work before the tool window was opened once. The start loads
 * the project's editor settings and may open the approval dialog for them; the dialog's answer can
 * change those settings. It also watches for a stopped server and asks the backend to start
 * programs on the project's machine while the chat says the server stopped. Side effect in the
 * backend: the bridge of the project is started (in a project without calu this ends with the
 * status "missing").
 */
class CaluStartup : ProjectActivity {
    override suspend fun execute(project: Project) {
        CaluFrontendService.of(project).start()
    }
}
