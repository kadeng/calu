package io.github.kadeng.calu.mobile.app

import io.github.kadeng.calu.mobile.chat.ChatPhase
import io.github.kadeng.calu.mobile.chat.ChatStatus
import io.github.kadeng.calu.mobile.chat.chatStatus
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.TooOld
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.ssh.ChangedHostKey
import io.github.kadeng.calu.mobile.ssh.KeyRefused
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeReview
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.testing.reviewFile
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.testing.sessionEvent
import io.github.kadeng.calu.mobile.web.WebIdentity
import io.github.kadeng.calu.mobile.web.testWebIdentity
import io.github.kadeng.calu.state.MAIN
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.security.GeneralSecurityException

private const val HOST_KEY = "SHA256:serverkey"

@OptIn(ExperimentalCoroutinesApi::class)
class ControllerTest {
    private val settings = MemorySettings(ConnectionSettings("box", 22, "kai"))
    private val notifier = RecordingNotifier()
    private val vault = FakeVault()
    private var clock = 1_000_000L
    private var webIdentity: () -> WebIdentity = { testWebIdentity() }

    /** A controller on the test's virtual time; its coroutines end with the test. */
    private fun TestScope.controller(connector: Connector) = Controller(
        settings = settings,
        vault = vault,
        connector = connector,
        notifier = notifier,
        scope = backgroundScope,
        io = StandardTestDispatcher(testScheduler),
        webIdentity = { webIdentity() },
        compute = StandardTestDispatcher(testScheduler),
        now = { clock },
    ).also { runCurrent() }

    /**
     * A controller that is online on [herd]: the host key is trusted already, and the test
     * fails unless the link is online. [later] are the herds of the connections made after
     * the first, in order.
     */
    private fun TestScope.online(herd: FakeHerd, vararg later: FakeHerd): Pair<Controller, FakeConnector> {
        settings.trustHostKey("box", 22, HOST_KEY)
        val connector = FakeConnector(HOST_KEY, herd, *later)
        val controller = controller(connector)
        controller.connect()
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        return controller to connector
    }

    @Test
    fun theAppsPublicKeyIsShownFromTheStart() = runTest {
        val controller = controller(FakeConnector())
        val state = controller.state.value
        assertTrue(state.publicKey.startsWith("ecdsa-sha2-nistp256 "))
        assertTrue(state.publicKey.endsWith(" calu-android"))
        assertTrue(state.keyFingerprint.startsWith("SHA256:"))
    }

    @Test
    fun aNewServerIsTrustedOnlyAfterTheUserSaysSo() = runTest {
        val herd = FakeHerd().apply { open.add(escalation(1)) }
        val connector = FakeConnector(HOST_KEY, herd)
        val controller = controller(connector)

        controller.connect()
        runCurrent()
        assertEquals(Link.HostKey(HOST_KEY, previous = null), controller.state.value.link)
        assertNull(settings.trustedHostKey("box", 22))
        assertFalse(controller.state.value.loaded)

        controller.trustHostKey()
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(HOST_KEY, settings.trustedHostKey("box", 22))
        assertTrue(controller.state.value.loaded)
        assertEquals(listOf(1), controller.state.value.waiting.map { it.id })
        assertEquals(SshTarget("box", 22, "kai", "calu"), connector.opened.last())
    }

    @Test
    fun aChangedHostKeyIsShownWithTheOldOne() = runTest {
        settings.trustHostKey("box", 22, "SHA256:old")
        val connector = FakeConnector(HOST_KEY, FakeHerd()).apply { failure = ChangedHostKey("SHA256:old", HOST_KEY) }
        val controller = controller(connector)

        controller.connect()
        runCurrent()
        assertEquals(Link.HostKey(HOST_KEY, previous = "SHA256:old"), controller.state.value.link)

        controller.trustHostKey()
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(HOST_KEY, settings.trustedHostKey("box", 22))
    }

    @Test
    fun thePasswordIsAskedUntilTheServerAcceptsOne() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        val controller = controller(FakeConnector(HOST_KEY, FakeHerd(password = "secret")))

        controller.connect()
        runCurrent()
        assertEquals(Link.Password(wrong = false), controller.state.value.link)

        controller.submitPassword("guess", remember = true)
        runCurrent()
        assertEquals(Link.Password(wrong = true), controller.state.value.link)
        assertNull(settings.password)

        controller.submitPassword("secret", remember = true)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals("secret", settings.password)
        assertTrue(controller.state.value.passwordRemembered)
    }

    @Test
    fun aPasswordIsRememberedOnlyOnRequest() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        val controller = controller(FakeConnector(HOST_KEY, FakeHerd(password = "secret")))
        controller.connect()
        runCurrent()
        controller.submitPassword("secret", remember = false)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertNull(settings.password)
    }

    @Test
    fun aRememberedPasswordIsUsedWithoutAQuestion() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        settings.password = "secret"
        val herd = FakeHerd(password = "secret").apply { open.add(escalation(1)) }
        val controller = controller(FakeConnector(HOST_KEY, herd))

        controller.connect()
        runCurrent()
        // Online, and the list was read: the server answered only because it got the password.
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(listOf(1), controller.state.value.waiting.map { it.id })
        assertEquals("secret", settings.password)
    }

    @Test
    fun aRememberedPasswordTheServerRefusesIsForgotten() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        settings.password = "old"
        val controller = controller(FakeConnector(HOST_KEY, FakeHerd(password = "secret")))
        controller.connect()
        runCurrent()
        assertEquals(Link.Password(wrong = true), controller.state.value.link)
        assertNull(settings.password)
        assertFalse(controller.state.value.passwordRemembered)
    }

    @Test
    fun aNewStepIsNotifiedOnce() = runTest {
        val herd = FakeHerd().apply { open.add(escalation(1)) }
        val (controller, _) = online(herd)
        assertEquals(listOf(1), notifier.posted)

        herd.add(escalation(2))
        runCurrent()
        assertEquals(listOf(1, 2), notifier.posted)
        assertEquals(listOf(1, 2), controller.state.value.waiting.map { it.id })
        // The list holds the whole step, not the watch's short form.
        assertTrue(controller.state.value.waiting.all { it.rendered.isNotEmpty() })

        herd.remove(1)
        runCurrent()
        assertEquals(listOf(2), notifier.shown)
        assertEquals(listOf(1, 2), notifier.posted)
    }

    @Test
    fun aStepIsNotNotifiedAgainAfterAReconnect() = runTest {
        val first = FakeHerd().apply { open.add(escalation(1)) }
        val second = FakeHerd().apply { open.addAll(listOf(escalation(1), escalation(2))) }
        val (controller, _) = online(first, second)

        first.fail("the network changed")
        runCurrent()
        assertEquals(Link.Failed("the network changed", retrying = true), controller.state.value.link)
        assertTrue(controller.state.value.loaded)
        assertTrue(first.closed)

        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(listOf(1, 2), notifier.posted)
    }

    @Test
    fun nothingIsNotifiedWhileTheAppIsOnScreenOrMuted() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)

        controller.setVisible(true)
        herd.add(escalation(1))
        runCurrent()
        controller.setVisible(false)

        controller.mute(clock + 60_000)
        herd.add(escalation(2))
        runCurrent()
        controller.mute(MUTED_FOREVER)
        herd.add(escalation(3))
        runCurrent()
        assertEquals(emptyList<Int>(), notifier.posted)
        assertEquals(listOf(1, 2, 3), controller.state.value.waiting.map { it.id })

        clock += 60_001
        controller.mute(0)
        assertEquals(0L, settings.muteUntil)
        herd.add(escalation(4))
        runCurrent()
        // The steps that came during the mute stay silent; the new one is told.
        assertEquals(listOf(4), notifier.posted)
    }

    @Test
    fun aMuteWithAnEndStopsByItself() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.mute(clock + 60_000)
        clock += 60_000
        herd.add(escalation(1))
        runCurrent()
        assertEquals(listOf(1), notifier.posted)
    }

    @Test
    fun aDecisionIsSentAndTheListReadAgain() = runTest {
        val herd = FakeHerd().apply { open.addAll(listOf(escalation(1), escalation(2))) }
        val (controller, _) = online(herd)

        controller.resolve(1, Decision.DENY, "not now")
        runCurrent()
        assertEquals(listOf(Triple(1, Decision.DENY, "not now")), herd.resolved)
        assertEquals(listOf(2), controller.state.value.waiting.map { it.id })
        assertEquals(listOf(2), notifier.shown)
        assertFalse(controller.state.value.busy)
        assertNull(controller.state.value.message)

        // Somebody else was faster with the second one.
        herd.open.clear()
        controller.resolve(2, Decision.ALLOW, "")
        runCurrent()
        assertEquals("This step was decided already.", controller.state.value.message)
        controller.dismissMessage()
        assertNull(controller.state.value.message)
    }

    @Test
    fun theSessionListFollowsTheSwitchForEndedSessions() = runTest {
        val herd = FakeHerd().apply {
            allSessions.addAll(listOf(session("a"), session("b", endedAt = "2026-12-03T09:30:00+00:00")))
        }
        val (controller, _) = online(herd)
        assertEquals(listOf("a"), controller.state.value.sessions.map { it.id })

        controller.setShowEnded(true)
        runCurrent()
        assertEquals(listOf("a", "b"), controller.state.value.sessions.map { it.id })
    }

    @Test
    fun theHistoryOfASessionIsLoadedAndCanBeEnlarged() = runTest {
        val running = session("a")
        val herd = FakeHerd().apply {
            allSessions.add(running)
            turns["a"] = (1..120).map { Turn(it, "turn $it", "2026-12-03T09:00:00+00:00") }
        }
        val (controller, _) = online(herd)

        controller.openHistory(running)
        assertNull(controller.state.value.history!!.turns)
        runCurrent()
        val first = controller.state.value.history!!
        assertEquals((71..120).toList(), first.turns!!.map { it.index })
        assertEquals(120, first.total)
        assertEquals(HISTORY_FIRST, first.limit)

        controller.openHistory(running, HISTORY_MOST)
        runCurrent()
        assertEquals(120, controller.state.value.history!!.turns!!.size)

        controller.closeHistory()
        assertNull(controller.state.value.history)
    }

    @Test
    fun aHistoryThatArrivesAfterItsViewWasClosedIsDropped() = runTest {
        val running = session("a")
        val herd = FakeHerd().apply { allSessions.add(running) }
        val (controller, _) = online(herd)
        controller.openHistory(running)
        controller.closeHistory()
        runCurrent()
        assertNull(controller.state.value.history)
    }

    @Test
    fun aServerThatStopsAnsweringCountsAsLost() = runTest {
        val silent = FakeHerd().apply { answersPings = false }
        val (controller, _) = online(silent, FakeHerd())

        advanceTimeBy(30_000 + 15_000 + 1)
        runCurrent()
        assertEquals(1, silent.pings)
        assertEquals(Link.Failed("The server does not answer.", retrying = true), controller.state.value.link)
        assertTrue(silent.closed)
    }

    @Test
    fun retryWaitsGrowThenRepeat() = runTest {
        val herd = FakeHerd()
        val (controller, connector) = online(herd)

        herd.fail("the network changed")
        runCurrent()
        assertEquals(1, connector.opened.size)

        // Every further attempt fails; each is due after the next wait of the list.
        for ((index, wait) in listOf(5_000L, 15_000L, 60_000L, 60_000L).withIndex()) {
            connector.failure = IOException("no route to host")
            advanceTimeBy(wait - 1)
            runCurrent()
            assertEquals("attempt ${index + 1} came early", 1 + index, connector.opened.size)
            advanceTimeBy(1)
            runCurrent()
            assertEquals("attempt ${index + 1} did not come", 2 + index, connector.opened.size)
            assertEquals(Link.Failed("no route to host", retrying = true), controller.state.value.link)
        }
    }

    @Test
    fun aFirstConnectionThatFailsIsNotTriedAgain() = runTest {
        val connector = FakeConnector(HOST_KEY, FakeHerd()).apply { failure = IOException("no route to host") }
        val controller = controller(connector)
        controller.connect()
        runCurrent()
        assertEquals(Link.Failed("no route to host", retrying = false), controller.state.value.link)
        assertFalse(controller.wantsConnection)

        advanceTimeBy(120_000)
        runCurrent()
        assertEquals(1, connector.opened.size)
    }

    @Test
    fun aRefusedKeyAndAnOldServerAreNotRetried() = runTest {
        for (failure in listOf(KeyRefused("kai"), TooOld("The calu on the server is too old."))) {
            val connector = FakeConnector(HOST_KEY, FakeHerd()).apply { this.failure = failure }
            val controller = controller(connector)
            controller.connect()
            runCurrent()
            assertEquals(Link.Failed(failure.message!!, retrying = false), controller.state.value.link)
            assertFalse(controller.wantsConnection)
        }
    }

    @Test
    fun withoutAServerNothingIsOpened() = runTest {
        settings.connection = ConnectionSettings(host = "", user = "kai")
        val connector = FakeConnector()
        val controller = controller(connector)
        controller.connect()
        runCurrent()
        assertEquals(Link.Failed("Enter the server and the user first.", retrying = false), controller.state.value.link)
        assertTrue(connector.opened.isEmpty())
    }

    @Test
    fun disconnectClosesTheConnectionAndClearsTheLists() = runTest {
        val herd = FakeHerd().apply {
            open.add(escalation(1))
            allSessions.add(session("a"))
        }
        val (controller, connector) = online(herd)

        controller.disconnect()
        runCurrent()
        val state = controller.state.value
        assertEquals(Link.Offline, state.link)
        assertFalse(state.loaded)
        assertTrue(state.waiting.isEmpty() && state.sessions.isEmpty())
        assertTrue(herd.closed)
        assertTrue(notifier.shown.isEmpty())
        assertFalse(controller.wantsConnection)

        advanceTimeBy(120_000)
        runCurrent()
        assertEquals(1, connector.opened.size)
    }

    @Test
    fun aRequestWithoutAConnectionSaysSo() = runTest {
        val controller = controller(FakeConnector())
        controller.resolve(1, Decision.ALLOW, "")
        runCurrent()
        assertEquals("Not connected.", controller.state.value.message)
    }

    @Test
    fun aNewKeyReplacesTheOldOneAndEndsTheConnection() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        val before = controller.state.value.publicKey

        controller.regenerateKey()
        runCurrent()
        assertNotEquals(before, controller.state.value.publicKey)
        assertEquals(2, vault.created)
        assertEquals(Link.Offline, controller.state.value.link)
        assertTrue(herd.closed)
    }

    @Test
    fun aChatIsOpenedOnTheConnectionAndClosedWithADetach() = runTest {
        val herd = FakeHerd().apply { allSessions.add(session("s1")) }
        herd.chat.recorded += sessionEvent("user.input", 1, "text" to "Fix the bug")
        val (controller, _) = online(herd)

        controller.openChat(session("s1"))
        assertEquals(ChatPhase.Attaching, controller.state.value.chat?.phase)
        runCurrent()

        val chat = controller.state.value.chat!!
        assertEquals(ChatPhase.Attached, chat.phase)
        assertEquals(listOf("s1" to 0), herd.chat.attached)
        // The user opened the chat, so the server may continue a session that has ended.
        assertEquals(listOf(false), herd.chat.automatic)
        assertEquals(1, chat.view.items.getValue(MAIN).size)

        controller.sendChat("And the tests")
        runCurrent()
        assertEquals(listOf("session.history", "chat.send"), herd.chat.calls.map { it.first })

        controller.closeChat()
        runCurrent()
        assertNull(controller.state.value.chat)
        assertEquals(listOf("detach", "attach s1", "detach"), herd.chat.log)
    }

    @Test
    fun theChatOpenedNextAttachesOnlyAfterTheClosedOneHasDetached() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.openChat(session("s1"))
        runCurrent()

        // Back and a tap on another session. The bridge takes its time with the detach.
        val slow = CompletableDeferred<Unit>()
        herd.chat.holdDetach = slow
        controller.closeChat()
        controller.openChat(session("s2"))
        runCurrent()
        // The new chat has sent nothing yet. An attach now could reach the bridge before the
        // detach, which would then detach the new chat.
        assertEquals(listOf("detach", "attach s1", "detach"), herd.chat.log)
        assertEquals(ChatPhase.Attaching, controller.state.value.chat?.phase)

        herd.chat.holdDetach = null
        slow.complete(Unit)
        runCurrent()
        assertEquals(listOf("detach", "attach s1", "detach", "detach", "attach s2"), herd.chat.log)
        assertEquals("s2", controller.state.value.chat?.view?.session?.sessionId)

        // A tap on a third session without closing the second: the second is detached first.
        controller.openChat(session("s3"))
        runCurrent()
        assertEquals(listOf("detach", "detach", "attach s3"), herd.chat.log.takeLast(3))
        assertEquals("s3", controller.state.value.chat?.view?.session?.sessionId)
        assertEquals(ChatPhase.Attached, controller.state.value.chat?.phase)
    }

    @Test
    fun aSessionWhoseProcessIsGoneIsNotAttachedAgainByAReconnect() = runTest {
        val first = FakeHerd()
        // The list still names the session as not ended, but its process seems gone: an
        // attach would make the server continue it.
        val second = FakeHerd().apply { allSessions.add(session("s1").copy(stale = true)) }
        val (controller, _) = online(first, second)
        controller.openChat(session("s1"))
        runCurrent()

        first.fail("the network is gone")
        runCurrent()
        advanceTimeBy(5_001)
        runCurrent()

        assertEquals(emptyList<String>(), second.chat.log)
        assertEquals(ChatStatus.Ended, chatStatus(controller.state.value.chat!!))
    }

    @Test
    fun aNewSessionsChatNamesItsPlaceAsTheListDoes() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        herd.chat.holdStart = CompletableDeferred()
        controller.startChat("/srv/a:b/api", "")
        runCurrent()
        // "host:directory", so a colon in the path is not taken for the end of a host's name.
        assertEquals("buildbox:/srv/a:b/api", controller.state.value.chat?.session?.where)
    }

    @Test
    fun aMessageThatWasOnItsWayAtADisconnectReportsNothing() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.openChat(session("s1"))
        runCurrent()

        // The request can no longer be written; its failure belongs to no screen any more.
        herd.chat.failure = IOException("broken pipe")
        controller.sendChat("too late")
        controller.disconnect()
        runCurrent()

        assertNull(controller.state.value.chat)
        assertNull(controller.state.value.message)
        assertEquals(listOf("session.history", "chat.send"), herd.chat.calls.map { it.first })
    }

    @Test
    fun aStepOfAnotherSessionIsNotifiedWhileAChatIsOpen() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.setVisible(true)
        controller.openChat(session("session-1"))
        runCurrent()

        // The chat shows the steps of its own session; the tabs with the list are hidden.
        herd.add(escalation(1))
        herd.add(escalation(2))
        runCurrent()
        assertEquals(listOf(2), notifier.posted)

        // With the tabs on screen the list and its badge show every step.
        controller.closeChat()
        runCurrent()
        herd.add(escalation(3))
        runCurrent()
        assertEquals(listOf(2), notifier.posted)
    }

    @Test
    fun aChatWhoseSessionEndedMeanwhileIsNotContinuedByAReconnect() = runTest {
        val first = FakeHerd()
        first.chat.recorded += sessionEvent("user.input", 1, "text" to "Fix the bug")
        // The session is no longer among the running ones when the app is back.
        val second = FakeHerd().apply { allSessions.add(session("s1", endedAt = "2026-12-03T09:30:00+00:00")) }
        val (controller, _) = online(first, second)
        controller.openChat(session("s1"))
        runCurrent()

        first.fail("the network is gone")
        runCurrent()
        advanceTimeBy(5_001)
        runCurrent()

        // An attach would make the server continue the conversation as a new session.
        assertEquals(emptyList<String>(), second.chat.log)
        val chat = controller.state.value.chat!!
        assertEquals(ChatStatus.Ended, chatStatus(chat))
        assertEquals(1, chat.view.items.getValue(MAIN).size)

        // "Continue" asks for it.
        controller.retryChat()
        runCurrent()
        assertEquals(listOf("detach", "attach s1"), second.chat.log)
        assertEquals(listOf(false), second.chat.automatic)
    }

    @Test
    fun aFailureOnlyTheUserCanFixClosesTheChat() = runTest {
        val first = FakeHerd()
        val second = FakeHerd().apply { allSessions.add(session("s1")) }
        val (controller, connector) = online(first, second)
        controller.openChat(session("s1"))
        runCurrent()

        connector.failure = KeyRefused("kai")
        first.fail("the network is gone")
        runCurrent()
        advanceTimeBy(5_001)
        runCurrent()
        assertFalse(controller.state.value.loaded)
        // The next connection may be to another server; the chat must not open there by itself.
        assertNull(controller.state.value.chat)

        controller.connect()
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertNull(controller.state.value.chat)
        assertEquals(emptyList<String>(), second.chat.log)
    }

    @Test
    fun anOpenChatGoesOnAfterTheConnectionWasRestored() = runTest {
        val first = FakeHerd()
        first.chat.recorded += sessionEvent("user.input", 1, "text" to "Fix the bug")
        val second = FakeHerd().apply { allSessions.add(session("s1")) }
        second.chat.recorded += first.chat.recorded
        second.chat.recorded += sessionEvent("assistant.text", 2, "text" to "Done.", "message_id" to "m2")
        val (controller, _) = online(first, second)
        controller.openChat(session("s1"))
        runCurrent()

        first.fail("the network is gone")
        runCurrent()
        assertEquals(ChatPhase.Offline, controller.state.value.chat?.phase)
        assertEquals(1, controller.state.value.chat?.view?.items?.getValue(MAIN)?.size)

        advanceTimeBy(5_001)
        runCurrent()
        val chat = controller.state.value.chat!!
        assertEquals(ChatPhase.Attached, chat.phase)
        assertEquals(listOf("s1" to 1), second.chat.attached)
        // The app attached by itself: it must not make the server continue an ended session
        // in a directory where another one works.
        assertEquals(listOf(true), second.chat.automatic)
        assertEquals(2, chat.view.items.getValue(MAIN).size)
    }

    @Test
    fun aNewSessionIsAskedForOnlyOnAServerThatStartsItWhereTheAppSays() = runTest {
        val old = FakeHerd().apply { canStart = false }
        val (controller, _) = online(old)
        assertFalse(controller.state.value.canStart)

        controller.startChat("~/work/api", "Add a health check")
        runCurrent()
        // An old bridge would start the session in the home directory of the SSH user.
        assertNull(controller.state.value.chat)
        assertEquals(emptyList<Pair<String, String?>>(), old.chat.started)
        assertEquals(
            "The calu on the server is too old to start a session from here. Update calu there.",
            controller.state.value.message,
        )
    }

    @Test
    fun aNewSessionOpensAsAChatThatNamesItsDirectory() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        assertTrue(controller.state.value.canStart)
        assertEquals("buildbox", controller.state.value.host)

        controller.startChat("  ~/work/api ", " Add a health check ")
        assertEquals("buildbox:~/work/api", controller.state.value.chat?.session?.where)
        assertEquals(ChatPhase.Attaching, controller.state.value.chat?.phase)
        runCurrent()

        assertEquals(listOf<Pair<String, String?>>("~/work/api" to "Add a health check"), herd.chat.started)
        val chat = controller.state.value.chat!!
        assertEquals(ChatPhase.Attached, chat.phase)
        assertEquals("started-1", chat.view.session.sessionId)
    }

    @Test
    fun withoutAConnectionNoChatIsOpenedAndDisconnectClosesAnOpenOne() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.openChat(session("s1"))
        runCurrent()

        controller.disconnect()
        runCurrent()
        assertNull(controller.state.value.chat)

        controller.openChat(session("s1"))
        runCurrent()
        assertNull(controller.state.value.chat)
        assertEquals("Not connected.", controller.state.value.message)
        // An event of the old connection reaches no chat.
        herd.chat.emit(sessionEvent("user.input", 1, "text" to "late"))
        runCurrent()
        assertNull(controller.state.value.chat)
    }

    @Test
    fun forgetPasswordRemovesTheRememberedOne() = runTest {
        settings.password = "secret"
        val controller = controller(FakeConnector())
        assertTrue(controller.state.value.passwordRemembered)
        controller.forgetPassword()
        assertNull(settings.password)
        assertFalse(controller.state.value.passwordRemembered)
    }

    @Test
    fun theAppIsBusyUntilTheLastOfTheOverlappingRequestsEnded() = runTest {
        val running = session("a")
        val herd = FakeHerd().apply {
            allSessions.add(running)
            open.addAll(listOf(escalation(1), escalation(2)))
        }
        val (controller, _) = online(herd)

        // The history of a view that was closed again answers while a decision is on its way.
        val history = CompletableDeferred<Unit>().also { herd.holdHistory = it }
        val decision = CompletableDeferred<Unit>().also { herd.holdResolve = it }
        controller.openHistory(running)
        controller.closeHistory()
        controller.resolve(1, Decision.ALLOW, "")
        runCurrent()
        assertTrue(controller.state.value.busy)
        history.complete(Unit)
        runCurrent()
        assertTrue(controller.state.value.busy)
        decision.complete(Unit)
        runCurrent()
        assertFalse(controller.state.value.busy)
        assertEquals(1, herd.resolved.size)

        // The other order, with a decision that fails.
        val later = CompletableDeferred<Unit>().also { herd.holdHistory = it }
        val failing = CompletableDeferred<Unit>().also { herd.holdResolve = it }
        controller.openHistory(running)
        controller.resolve(2, Decision.ALLOW, "")
        runCurrent()
        failing.completeExceptionally(IOException("no database"))
        runCurrent()
        assertEquals("no database", controller.state.value.message)
        assertTrue(controller.state.value.busy)
        later.complete(Unit)
        runCurrent()
        assertFalse(controller.state.value.busy)
    }

    @Test
    fun aDiscardedCommentThatFailsAfterItsChangeWasLeftIsAMessage() = runTest {
        val file = reviewFile("a.py", null, "one\n")
        val server = FakeReview().apply { uncommitted = listOf(file) }
        val (controller, _) = online(FakeHerd().apply { review = server })
        controller.openChat(session("s1"))
        controller.openReview()
        val review = controller.review!!
        review.show(null)
        runCurrent()
        review.write(file, file.diff.hunks.single().single())
        val gate = CompletableDeferred<Unit>().also { server.gate = it }
        review.send("Why?")
        runCurrent()
        review.discard()
        server.gate = null
        review.closeChange()
        runCurrent()
        assertNull(controller.state.value.message)
        server.failure = IOException("no session runs")
        gate.complete(Unit)
        runCurrent()
        assertEquals("The comment on a.py was not sent: no session runs", controller.state.value.message)
        assertNull(controller.state.value.review!!.shown)
    }

    @Test
    fun theWebInterfaceStaysOpenOverALostConnectionAndClosesWithTheUsersDisconnect() = runTest {
        val first = FakeHerd()
        val second = FakeHerd()
        val (controller, _) = online(first, second)
        controller.openWeb()
        controller.openWeb()
        runCurrent()
        val web = controller.state.value.web
        assertNotNull(web)

        first.fail("the network changed")
        runCurrent()
        assertTrue(controller.state.value.link is Link.Failed)
        assertSame("the page goes on with the next connection", web, controller.state.value.web)
        advanceTimeBy(6_000)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertSame(web, controller.state.value.web)

        controller.disconnect()
        assertNull(controller.state.value.web)
        controller.openWeb()
        runCurrent()
        assertNull(controller.state.value.web)
        assertEquals("Not connected.", controller.state.value.message)
    }

    @Test
    fun theWebInterfaceSignsInWithThePasswordOfTheOpenConnection() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        val controller = controller(FakeConnector(HOST_KEY, FakeHerd("secret"), FakeHerd("secret"), FakeHerd()))
        fun opened(path: String = "/"): String? {
            controller.openWeb(path)
            runCurrent()
            val web = controller.state.value.web!!
            assertEquals(path, web.path)
            controller.closeWeb()
            return web.password
        }
        // Typed and not remembered.
        controller.connect()
        runCurrent()
        controller.submitPassword("guess", remember = false)
        runCurrent()
        controller.submitPassword("secret", remember = false)
        runCurrent()
        assertEquals("secret", opened("/sessions/a/live"))
        controller.forgetPassword()
        assertNull(opened())

        // Remembered, on the next connection.
        settings.password = "secret"
        controller.connect()
        runCurrent()
        assertEquals("secret", opened())

        // A server that asks for none: the app does not offer it the password of another one.
        controller.connect()
        runCurrent()
        assertNull(opened())
        controller.disconnect()
    }

    @Test
    fun aWebInterfaceWithoutAKeyIsReported() = runTest {
        webIdentity = { throw GeneralSecurityException("the key store is locked") }
        val (controller, _) = online(FakeHerd())
        controller.openWeb()
        runCurrent()
        assertNull(controller.state.value.web)
        assertEquals(
            "The web interface cannot be opened: the key store is locked",
            controller.state.value.message,
        )
    }
}
