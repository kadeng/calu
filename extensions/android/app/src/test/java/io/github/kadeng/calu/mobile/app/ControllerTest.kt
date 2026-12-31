package io.github.kadeng.calu.mobile.app

import io.github.kadeng.calu.mobile.chat.ChatPhase
import io.github.kadeng.calu.mobile.chat.ChatStatus
import io.github.kadeng.calu.mobile.chat.chatStatus
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.TooOld
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.mobile.rpc.RpcError
import io.github.kadeng.calu.mobile.ssh.ChangedHostKey
import io.github.kadeng.calu.mobile.ssh.KeyRefused
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeReview
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.FakeWeb
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.testing.SleepingPhone
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.testing.reviewFile
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.testing.sessionEvent
import io.github.kadeng.calu.mobile.web.Tunnel
import io.github.kadeng.calu.mobile.web.WebIdentity
import io.github.kadeng.calu.mobile.web.ask
import io.github.kadeng.calu.mobile.web.testKeys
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
    private val phone = SleepingPhone()
    private var sleep: Sleep = NeverAsleep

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
        sleep = sleep,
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
    fun aDecisionLostWithTheConnectionSaysSoButNotAfterADisconnect() = runTest {
        for (byTheUser in listOf(false, true)) {
            val herd = FakeHerd().apply { open.add(escalation(1)) }
            val (controller, _) = online(herd, FakeHerd().apply { open.add(escalation(1)) })
            val answer = CompletableDeferred<Unit>().also { herd.holdResolve = it }
            controller.openStep(1)
            controller.drafts.notes["1"] = "kept"
            controller.resolve(1, Decision.ALLOW, "kept")
            runCurrent()
            if (byTheUser) controller.disconnect() else herd.fail("the network changed")
            answer.completeExceptionally(RpcClosed("the network changed"))
            runCurrent()
            assertFalse(controller.state.value.busy)
            val message = controller.state.value.message
            if (byTheUser) {
                assertNull(message)
                continue
            }
            assertTrue(message.orEmpty().startsWith("The connection was lost before the server confirmed your decision."))
            // The message, the step and the note are still there once the connection is back.
            advanceTimeBy(5_001)
            runCurrent()
            assertEquals(Link.Online("1.2.3"), controller.state.value.link)
            assertEquals(message, controller.state.value.message)
            assertEquals(OpenStep(escalation(1)), controller.state.value.step)
            assertEquals("kept", controller.drafts.notes["1"])
            controller.disconnect()
        }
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

    /**
     * An open history view stays while a lost connection is being restored. It closes when that
     * fails for good, and the next connection starts without it.
     */
    @Test
    fun aHistoryStaysWhileTheConnectionIsRestoredAndClosesWhenThatFailsForGood() = runTest {
        val running = session("a")
        val herd = FakeHerd().apply { allSessions.add(running) }
        val (controller, connector) = online(herd, FakeHerd())
        controller.openHistory(running)
        runCurrent()
        connector.failure = KeyRefused("kai")
        herd.fail("the network changed")
        runCurrent()
        assertEquals(running, controller.state.value.history?.session)

        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(false, (controller.state.value.link as Link.Failed).retrying)
        assertNull(controller.state.value.history)

        // The next connection may be to another server: it starts without the old view.
        connector.failure = null
        controller.connect()
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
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

    /** A long replay is on its way, and the answer to the sign of life waits behind it. */
    @Test
    fun aConnectionOnWhichBytesStillArriveIsKept() = runTest {
        val slow = FakeHerd().apply { holdPing = CompletableDeferred() }
        val (controller, connector) = online(slow, FakeHerd())

        advanceTimeBy(30_000)
        runCurrent()
        assertEquals(1, slow.pings)
        repeat(10) {
            slow.received += 1
            advanceTimeBy(15_000)
            runCurrent()
        }
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals("one request waits, no second one", 1, slow.pings)

        // The replay is there, and the answer behind it: the next request comes after the usual wait.
        slow.holdPing!!.complete(Unit)
        runCurrent()
        advanceTimeBy(30_001)
        runCurrent()
        assertEquals(2, slow.pings)
        assertEquals(1, connector.opened.size)
    }

    @Test
    fun aConnectionOnWhichNothingArrivesAnyMoreIsLostInTheMiddleOfAnAnswer() = runTest {
        val broken = FakeHerd().apply { answersPings = false }
        val (controller, _) = online(broken, FakeHerd())

        advanceTimeBy(30_000)
        runCurrent()
        assertEquals(1, broken.pings)
        broken.received += 1_000_000
        advanceTimeBy(15_000)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        advanceTimeBy(15_001)
        runCurrent()
        assertEquals(Link.Failed("The server does not answer.", retrying = true), controller.state.value.link)
        assertTrue(broken.closed)
    }

    @Test
    fun theScreenThatComesBackRestoresALostConnectionAtOnce() = runTest {
        val first = FakeHerd()
        val (controller, connector) = online(first, FakeHerd())
        first.fail("the network is gone")
        runCurrent()
        connector.failure = IOException("no route to host")
        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(2, connector.opened.size)

        controller.setVisible(true)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(3, connector.opened.size)

        // The activity says so several times while it stays on the screen.
        controller.setVisible(true)
        runCurrent()
        assertEquals(3, connector.opened.size)
    }

    @Test
    fun theScreenThatComesBackAsksAnOpenConnectionForASignOfLifeAtOnce() = runTest {
        val dead = FakeHerd()
        val (controller, _) = online(dead, FakeHerd())
        dead.answersPings = false
        assertEquals(0, dead.pings)

        controller.setVisible(true)
        runCurrent()
        assertEquals(1, dead.pings)
        advanceTimeBy(15_001)
        runCurrent()
        assertEquals(Link.Failed("The server does not answer.", retrying = true), controller.state.value.link)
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

    /** Hours without a network, with the phone asleep; meanwhile one step was decided and two others came. */
    @Test
    fun aLongTimeOfflineEndsWithTheStepsThatCameMeanwhile() = runTest {
        sleep = phone
        val before = FakeHerd().apply { open += listOf(escalation(1), escalation(2)) }
        val after = FakeHerd().apply { open += listOf(escalation(2), escalation(3), escalation(4)) }
        val (controller, connector) = online(before, after)
        assertEquals(listOf(1, 2), notifier.posted)
        assertFalse("a connection without news lets the phone sleep", phone.awake)

        connector.offline = true
        before.fail("the network is gone")
        runCurrent()
        assertTrue("the first attempts come quickly", phone.awake)
        advanceTimeBy(20_001)
        runCurrent()
        assertEquals(3, connector.opened.size)
        repeat(3 * 60) { minute ->
            assertFalse("the phone may sleep in minute $minute", phone.awake)
            assertEquals(3 + minute, connector.opened.size)
            advanceTimeBy(60_000)
            runCurrent()
        }
        assertEquals(Link.Failed("no route to host", retrying = true), controller.state.value.link)
        assertEquals("the notifications of the steps stay", listOf(1, 2), notifier.shown)

        connector.offline = false
        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals("a step is notified once", listOf(1, 2, 3, 4), notifier.posted)
        assertEquals(listOf(2, 3, 4), notifier.shown)
        assertTrue(notifier.needed.isEmpty())
        assertFalse(phone.awake)
    }

    @Test
    fun aDisconnectBetweenTwoAttemptsEndsThem() = runTest {
        sleep = phone
        val herd = FakeHerd()
        val (controller, connector) = online(herd, FakeHerd())
        connector.offline = true
        herd.fail("the network is gone")
        advanceTimeBy(7_000)
        runCurrent()
        assertEquals(2, connector.opened.size)
        assertTrue(phone.awake)

        connector.offline = false
        controller.disconnect()
        controller.networkAvailable()
        advanceTimeBy(3_600_000)
        runCurrent()
        assertEquals(2, connector.opened.size)
        assertEquals(Link.Offline, controller.state.value.link)
        assertFalse(phone.awake)
    }

    /** The network goes while the connection is opened: at first no answer to the login, then none to the first list. */
    @Test
    fun anAttemptThatHangsIsGivenUpAndRepeated() = runTest {
        sleep = phone
        val first = FakeHerd()
        val mute = FakeHerd().apply { holdWaiting = CompletableDeferred() }
        val (controller, connector) = online(first, mute, FakeHerd().apply { open.add(escalation(1)) })
        connector.answers = false
        first.fail("the network is gone")
        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(Link.Connecting, controller.state.value.link)
        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(Link.Failed("The server does not answer.", retrying = true), controller.state.value.link)

        connector.answers = true
        advanceTimeBy(15_000)
        runCurrent()
        assertEquals(Link.Connecting, controller.state.value.link)
        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(Link.Failed("The server does not answer.", retrying = true), controller.state.value.link)
        assertTrue(mute.closed)

        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(listOf(1), notifier.posted)
    }

    @Test
    fun aSleepingPhoneIsWokenToCheckTheConnection() = runTest {
        sleep = phone
        val dead = FakeHerd().apply { answersPings = false }
        val (controller, _) = online(dead, FakeHerd())
        advanceTimeBy(299_999)
        runCurrent()
        assertEquals(0, dead.pings)
        assertFalse(phone.awake)

        advanceTimeBy(1)
        runCurrent()
        assertEquals(1, dead.pings)
        assertTrue(phone.awake)
        advanceTimeBy(15_000 + 5_001)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertTrue(dead.closed)
    }

    /** A sleeping phone has no alarm while the app waits for the answer, so nothing would end that wait. */
    @Test
    fun aReportDuringTheCheckDoesNotLetThePhoneSleep() = runTest {
        sleep = phone
        val dead = FakeHerd().apply { answersPings = false }
        online(dead, FakeHerd())
        advanceTimeBy(300_000)
        runCurrent()
        assertEquals(1, dead.pings)
        dead.add(escalation(1))
        runCurrent()
        assertEquals(listOf(1), notifier.posted)
        assertTrue("the check still waits for its answer", phone.awake)
    }

    /** The other way round: the check ends while the lists are still read after a report. */
    @Test
    fun theEndOfTheCheckDoesNotLetThePhoneSleepDuringAReport() = runTest {
        sleep = phone
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        herd.holdWaiting = CompletableDeferred()
        herd.add(escalation(1))
        runCurrent()
        assertTrue(phone.awake)
        controller.networkAvailable()
        runCurrent()
        assertEquals("the check has its answer", 1, herd.pings)
        assertTrue(phone.awake)

        herd.holdWaiting!!.complete(Unit)
        runCurrent()
        assertFalse(phone.awake)
    }

    @Test
    fun thePhoneStaysAwakeDuringALoginWithThePassword() = runTest {
        sleep = phone
        settings.trustHostKey("box", 22, HOST_KEY)
        val herd = FakeHerd(password = "secret")
        val controller = controller(FakeConnector(HOST_KEY, herd))
        controller.connect()
        runCurrent()
        assertEquals(Link.Password(wrong = false), controller.state.value.link)
        assertFalse("nothing happens until the user answers", phone.awake)

        herd.holdWaiting = CompletableDeferred()
        controller.submitPassword("secret", remember = false)
        runCurrent()
        assertTrue(phone.awake)
        herd.holdWaiting!!.complete(Unit)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertFalse(phone.awake)
    }

    /** The new step is known to the server only, and the phone would sleep before its notification. */
    @Test
    fun thePhoneStaysAwakeUntilTheStepsAfterAReconnectAreNotified() = runTest {
        sleep = phone
        val before = FakeHerd()
        val after = FakeHerd().apply {
            open.add(escalation(1))
            holdWatch = CompletableDeferred()
        }
        val (controller, _) = online(before, after)
        before.fail("the network is gone")
        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertTrue(notifier.posted.isEmpty())
        assertTrue(phone.awake)

        after.holdWatch!!.complete(Unit)
        runCurrent()
        assertEquals(listOf(1), notifier.posted)
        assertFalse(phone.awake)
    }

    @Test
    fun anotherNetworkChecksTheOpenConnectionAtOnce() = runTest {
        sleep = phone
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.networkAvailable()
        runCurrent()
        assertEquals(1, herd.pings)
        assertFalse("the answer is there", phone.awake)
        advanceTimeBy(299_999)
        runCurrent()
        assertEquals(1, herd.pings)
    }

    /** Android ended the app's process while a step waited, and starts its service again on the road. */
    @Test
    fun aNewProcessRestoresTheConnectionAndRepeatsNoNotification() = runTest {
        val herd = FakeHerd().apply { open.add(escalation(1)) }
        online(herd)
        assertEquals(listOf(1), notifier.posted)

        val connector = FakeConnector(HOST_KEY, FakeHerd().apply { open += listOf(escalation(1), escalation(2)) })
        connector.offline = true
        val next = controller(connector)
        next.resume()
        runCurrent()
        assertEquals(Link.Failed("no route to host", retrying = true), next.state.value.link)
        connector.offline = false
        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), next.state.value.link)
        assertEquals(listOf(1, 2), notifier.posted)

        next.resume()
        runCurrent()
        assertEquals("an open connection is kept", 2, connector.opened.size)
    }

    @Test
    fun aNewProcessThatNeedsThePasswordSaysSo() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        val controller = controller(FakeConnector(HOST_KEY, FakeHerd(password = "secret")))
        controller.resume()
        runCurrent()
        assertEquals(listOf<Link>(Link.Password(wrong = false)), notifier.needed)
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
    fun theAgentsOfADirectoryAreAskedForAndTheChosenOneIsStarted() = runTest {
        val savant = AgentChoice("pydantic_ai", "Pydantic AI", "subq:subq-savant-latest")
        val offered = listOf(AgentChoice("claude", "Claude Code", "opus"), savant)
        val herd = FakeHerd().apply { agents["~/work/api"] = offered }
        val (controller, _) = online(herd)
        assertEquals(offered, controller.agentsIn(" ~/work/api "))

        controller.startChat("~/work/api", "", savant)
        runCurrent()
        assertEquals(listOf<AgentChoice?>(savant), herd.chat.startedOn)

        // Nothing to choose from is no failure: the start takes the default or says what is wrong.
        herd.agentsFailure = RpcError(-32602, "directory is an absolute path")
        assertEquals(emptyList<AgentChoice>(), controller.agentsIn("work"))
        herd.agentsFailure = null
        herd.answersAgents = false
        assertEquals(emptyList<AgentChoice>(), controller.agentsIn("~/work/api"))
        controller.disconnect()
        runCurrent()
        assertEquals(emptyList<AgentChoice>(), controller.agentsIn("~/work/api"))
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
        controller.disconnect()
        controller.connect()
        runCurrent()
        assertNull(opened())
        controller.disconnect()
    }

    /** Online on a server that needs the password "secret", typed and not remembered. [later] are the herds after it. */
    private fun TestScope.unlocked(vararg later: FakeHerd): Triple<Controller, FakeConnector, FakeHerd> {
        settings.trustHostKey("box", 22, HOST_KEY)
        val herd = FakeHerd("secret")
        val connector = FakeConnector(HOST_KEY, herd, *later)
        val controller = controller(connector)
        controller.connect()
        runCurrent()
        controller.submitPassword("secret", remember = false)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        return Triple(controller, connector, herd)
    }

    @Test
    fun aConnectionThatWasLostIsRestoredWithTheTypedPassword() = runTest {
        val second = FakeHerd("secret")
        val (controller, connector, first) = unlocked(second, FakeHerd("secret"))
        first.fail("the network changed")
        runCurrent()
        // The first attempt fails too; the password outlasts it.
        connector.failure = IOException("no route to host")
        advanceTimeBy(5_001)
        runCurrent()
        second.add(escalation(1))
        advanceTimeBy(15_001)
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
        assertEquals(listOf(1), notifier.posted)
        assertNull(notifier.needs)
        assertNull("nothing is stored", settings.password)

        // A disconnect forgets it.
        controller.disconnect()
        controller.connect()
        runCurrent()
        assertEquals(Link.Password(wrong = false), controller.state.value.link)
    }

    @Test
    fun aConnectionThatNeedsTheUserSaysSoOnceOffScreen() = runTest {
        // Meanwhile the server has another password.
        val (controller, _, first) = unlocked(FakeHerd("changed"))
        controller.setVisible(true)
        controller.setVisible(false)
        first.fail("the network changed")
        runCurrent()
        assertNull("the app tries again by itself", notifier.needs)
        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(Link.Password(wrong = true), controller.state.value.link)
        assertEquals(listOf<Link>(Link.Password(wrong = true)), notifier.needed)
        advanceTimeBy(600_000)
        runCurrent()
        assertEquals(1, notifier.needed.size)

        // The screen asks the question itself.
        controller.setVisible(true)
        assertNull(notifier.needs)
        controller.submitPassword("guess", remember = true)
        runCurrent()
        assertEquals(Link.Password(wrong = true), controller.state.value.link)
        assertNull(settings.password)
        assertEquals(1, notifier.needed.size)
    }

    @Test
    fun aChangedHostKeyIsAnnouncedAndGetsNoPasswordByItself() = runTest {
        val (controller, connector, first) = unlocked(FakeHerd("secret"))
        controller.openWeb()
        runCurrent()
        assertEquals("secret", controller.state.value.web!!.password)
        first.fail("the network changed")
        runCurrent()
        connector.failure = ChangedHostKey(HOST_KEY, "SHA256:other")
        advanceTimeBy(5_001)
        runCurrent()
        val asked = Link.HostKey("SHA256:other", previous = HOST_KEY)
        assertEquals(listOf<Link>(asked), notifier.needed)
        assertNull("the web interface would sign in there by itself", controller.state.value.web)

        // Trusting the key is no consent to send the password there.
        settings.trustHostKey("box", 22, HOST_KEY)
        controller.connect()
        runCurrent()
        assertEquals(Link.Password(wrong = false), controller.state.value.link)
    }

    @Test
    fun aFailureThatEndsTheConnectionIsAnnouncedOffScreenAndSilentlyWhenMuted() = runTest {
        for ((visible, muted) in listOf(false to false, true to false, false to true)) {
            val herd = FakeHerd()
            val (controller, connector) = online(herd)
            notifier.silent.clear()
            controller.setVisible(visible)
            controller.mute(if (muted) MUTED_FOREVER else 0)
            connector.failure = KeyRefused("kai")
            herd.fail("the network changed")
            advanceTimeBy(5_001)
            runCurrent()
            assertTrue(controller.state.value.link is Link.Failed)
            assertEquals("visible $visible, muted $muted", if (visible) emptyList() else listOf(muted), notifier.silent)
        }
        // The user's own first connection fails on the screen; it was never online.
        notifier.needed.clear()
        controller(FakeConnector(HOST_KEY).apply { failure = KeyRefused("kai") }).connect()
        runCurrent()
        assertEquals(emptyList<Link>(), notifier.needed)
    }

    @Test
    fun aNetworkThatIsBackRestoresTheConnectionAtOnce() = runTest {
        val first = FakeHerd()
        val (controller, connector) = online(first, FakeHerd())
        // While the app is online, a new network changes nothing.
        controller.networkAvailable()
        runCurrent()
        assertEquals(1, connector.opened.size)

        first.fail("the network is gone")
        runCurrent()
        connector.failure = IOException("no route to host")
        advanceTimeBy(5_001)
        runCurrent()
        assertEquals(2, connector.opened.size)
        controller.networkAvailable()
        runCurrent()
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)

        // Nobody wants a connection after a disconnect.
        controller.disconnect()
        controller.networkAvailable()
        runCurrent()
        assertEquals(3, connector.opened.size)
    }

    @Test
    fun aStepIsSeenOnlyWhereTheScreenShowsIt() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.setVisible(true)

        /** Let step [id] wait, and say whether a notification told of it. */
        fun notified(id: Int): Boolean {
            herd.add(escalation(id))
            runCurrent()
            return id in notifier.posted
        }
        assertFalse("the list", notified(1))
        controller.showTab(Tab.SETTINGS)
        assertTrue("another tab", notified(2))
        controller.showTab(Tab.WAITING)
        controller.openStep(1)
        assertTrue("the view of another step", notified(3))
        controller.closeStep()
        controller.openWeb()
        runCurrent()
        assertTrue("the web interface", notified(4))
        controller.closeWeb()
        controller.openChat(session("session-5"))
        runCurrent()
        assertFalse("the chat of its session", notified(5))
        controller.closeChat()
        controller.openChat(session("session-6"))
        controller.openReview()
        runCurrent()
        assertTrue("the review over that chat", notified(6))
        controller.closeChat()
        runCurrent()
        assertFalse("the list again", notified(7))
        // Leaving the app announces nothing a second time.
        controller.setVisible(false)
        runCurrent()
        assertEquals(listOf(2, 3, 4, 6), notifier.posted)
    }

    @Test
    fun aNotificationsStepIsOpenedOnceTheListIsThere() = runTest {
        settings.trustHostKey("box", 22, HOST_KEY)
        val herd = FakeHerd().apply { open.addAll(listOf(escalation(1), escalation(2))) }
        val controller = controller(FakeConnector(HOST_KEY, herd, FakeHerd()))
        // The app's process was ended; the notification is still there.
        controller.openStep(2)
        assertNull(controller.state.value.step)
        controller.connect()
        runCurrent()
        assertEquals(OpenStep(escalation(2)), controller.state.value.step)
        controller.closeStep()
        controller.refresh()
        runCurrent()
        assertNull("it opens once", controller.state.value.step)

        controller.openStep(9)
        controller.refresh()
        runCurrent()
        assertNull(controller.state.value.step)
        assertEquals("This step no longer waits.", controller.state.value.message)
    }

    @Test
    fun aStepDecidedElsewhereStaysOpenAndSaysSoAndOneDecidedHereCloses() = runTest {
        val herd = FakeHerd().apply { open.addAll(listOf(escalation(1), escalation(2), escalation(3))) }
        val (controller, _) = online(herd)
        controller.openStep(1)
        controller.drafts.notes["1"] = "half a note"
        controller.drafts.notes["2"] = "for later"
        herd.remove(1)
        runCurrent()
        assertEquals(OpenStep(escalation(1), gone = true), controller.state.value.step)
        assertEquals("half a note", controller.drafts.notes["1"])
        controller.closeStep()
        assertEquals(mapOf("2" to "for later"), controller.drafts.notes)

        // The watch reports the change before the server has answered the decision made here.
        val seen = mutableListOf<OpenStep?>()
        herd.whileResolving = {
            runCurrent()
            seen += controller.state.value.step
        }
        controller.openStep(2)
        controller.resolve(2, Decision.ALLOW, "for later")
        runCurrent()
        assertEquals(listOf<OpenStep?>(OpenStep(escalation(2))), seen)
        assertNull(controller.state.value.step)
        assertEquals(emptyMap<String, String>(), controller.drafts.notes)

        // A decision that fails keeps the view and the note.
        controller.openStep(3)
        controller.drafts.notes["3"] = "kept"
        herd.resolveFailure = IOException("no database")
        controller.resolve(3, Decision.DENY, "kept")
        runCurrent()
        controller.refresh()
        runCurrent()
        assertEquals(OpenStep(escalation(3)), controller.state.value.step)
        assertEquals("kept", controller.drafts.notes["3"])
    }

    @Test
    fun aMessageThatFailsAfterItsChatWasClosedIsADraftOfThatSession() = runTest {
        val herd = FakeHerd()
        val (controller, _) = online(herd)
        controller.openChat(session("s1"))
        runCurrent()
        val gate = CompletableDeferred<Unit>().also { herd.chat.holdCall = it }
        controller.sendChat("Do it")
        runCurrent()
        controller.closeChat()
        herd.chat.failure = IOException("broken pipe")
        gate.complete(Unit)
        runCurrent()
        assertEquals(mapOf("s1" to "Do it"), controller.drafts.messages)
        controller.disconnect()
        assertEquals("the next server may be another one", emptyMap<String, String>(), controller.drafts.messages)
    }

    @Test
    fun aChatOpensItsPaneOnceTheSessionIsAttached() = runTest {
        FakeWeb().use { server ->
            val herd = FakeHerd().apply { web = { server.dial() } }
            val (controller, _) = online(herd)
            val slow = CompletableDeferred<Unit>().also { herd.chat.holdDetach = it }
            controller.openChat(session("s1"))
            runCurrent()
            assertEquals(ChatPhase.Attaching, controller.state.value.chat?.phase)
            assertNull("the session has no settled id yet", controller.state.value.web)
            herd.chat.holdDetach = null
            slow.complete(Unit)
            runCurrent()
            assertEquals("/pane#dir=%2Fhome%2Fkai%2Fproject&session=s1", controller.state.value.web?.path)

            // The app's own chat stays below the pane and is there when only the pane is closed.
            controller.closePane()
            runCurrent()
            assertNull(controller.state.value.web)
            assertEquals(ChatPhase.Attached, controller.state.value.chat?.phase)

            controller.openPane()
            runCurrent()
            assertNotNull(controller.state.value.web)
            controller.closeChat()
            runCurrent()
            assertNull(controller.state.value.web)
            assertNull(controller.state.value.chat)
        }
    }

    @Test
    fun withoutAPaneOnTheServerTheAppsOwnChatStaysAndNothingIsReported() = runTest {
        FakeWeb(reply = { "404 Not Found" to "no such page" }).use { old ->
            for (way in listOf<(Int) -> Tunnel>({ throw IOException("connection refused") }, { old.dial() })) {
                val (controller, _) = online(FakeHerd().apply { web = way })
                controller.openChat(session("s1"))
                runCurrent()
                assertEquals(ChatPhase.Attached, controller.state.value.chat?.phase)
                assertNull(controller.state.value.web)
                assertNull(controller.state.value.message)
            }
        }
    }

    @Test
    fun aChatThatWasLeftOpensNoPane() = runTest {
        FakeWeb().use { server ->
            val herd = FakeHerd().apply { web = { server.dial() } }
            val (controller, _) = online(herd)
            val slow = CompletableDeferred<Unit>().also { herd.chat.holdDetach = it }
            controller.openChat(session("s1"))
            runCurrent()
            controller.closeChat()
            herd.chat.holdDetach = null
            slow.complete(Unit)
            runCurrent()
            assertNull(controller.state.value.web)

            // The user left while the pane's certificate was read.
            controller.openChat(session("s1"))
            runCurrent()
            controller.closePane()
            controller.openPane()
            controller.closeChat()
            runCurrent()
            assertNull(controller.state.value.web)
        }
    }

    @Test
    fun theChatBelowThePaneFollowsTheSessionThePaneAttaches() = runTest {
        FakeWeb().use { server ->
            val herd = FakeHerd().apply { web = { server.dial() } }
            herd.allSessions += listOf(session("s1"), session("s2", name = "Second"))
            val (controller, _) = online(herd)
            controller.paneAttached("s2", "/home/kai/project")
            assertNull("no chat is open", controller.state.value.chat)
            controller.openChat(session("s1"))
            runCurrent()
            val pane = controller.state.value.web
            assertNotNull(pane)

            controller.paneAttached("s1", "/home/kai/project")
            runCurrent()
            assertEquals("the chat shows it already", listOf("s1"), herd.chat.attached.map { it.first })

            controller.openReview()
            controller.paneAttached("s2", "/home/kai/project")
            runCurrent()
            assertEquals(listOf("s1", "s2"), herd.chat.attached.map { it.first })
            assertEquals("the pane has attached it; nothing is continued", listOf(false, true), herd.chat.automatic)
            assertEquals("Second", controller.state.value.chat?.session?.name)
            assertNull("it showed the other session's directory", controller.state.value.review)
            assertSame("the page stays", pane, controller.state.value.web)

            // A session that is not in the list yet: the pane started or continued it.
            controller.paneAttached("s3", "/srv/api")
            runCurrent()
            assertEquals("s3", controller.state.value.chat?.view?.session?.sessionId)
            assertTrue(controller.state.value.chat!!.session.where.endsWith(":/srv/api"))
            assertSame(pane, controller.state.value.web)
            controller.disconnect()
        }
    }

    @Test
    fun aStepOfThePanesSessionIsSeenAndOneUnderTheReviewIsNot() = runTest {
        FakeWeb().use { server ->
            val herd = FakeHerd().apply { web = { server.dial() } }
            val (controller, _) = online(herd)
            controller.setVisible(true)
            controller.openChat(session("session-1"))
            runCurrent()
            assertNotNull(controller.state.value.web)
            herd.add(escalation(1))
            herd.add(escalation(2))
            runCurrent()
            assertEquals("another session's step", listOf(2), notifier.posted)
            controller.openReview()
            herd.add(escalation(1).copy(id = 3))
            runCurrent()
            assertEquals(listOf(2, 3), notifier.posted)
            controller.disconnect()
        }
    }

    @Test
    fun theStateOfThePaneIsKeptUntilTheDisconnectAndNotWrittenAfterIt() = runTest {
        val (controller, _) = online(FakeHerd())
        val open = controller.drafts.pane
        open.json = "{}"
        assertEquals("{}", controller.drafts.pane.json)
        controller.disconnect()
        assertEquals("", controller.drafts.pane.json)
        // The page saves once more while it is closed. The next server may be another one.
        open.json = "{\"late\":1}"
        assertEquals("", controller.drafts.pane.json)
    }

    @Test
    fun aWebInterfaceThatDoesNotAnswerNamesItsPort() = runTest {
        settings.connection = settings.connection.copy(webPort = 9001)
        val (identity, store) = testKeys()
        webIdentity = { identity }
        val herd = FakeHerd().apply { web = { throw IOException("connection refused") } }
        val (controller, _) = online(herd)
        controller.openWeb()
        runCurrent()
        val page = ask(controller.state.value.web!!.address, store, "GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        assertTrue(page, "Nothing answered on port 9001 of the server (connection refused)." in page)
        assertTrue(page, "enter it on the connection screen" in page)
        controller.closeWeb()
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
