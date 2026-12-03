package io.github.kadeng.calu.mobile.ssh

import io.github.kadeng.calu.mobile.testing.SoftwareIdentity
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.math.BigInteger
import java.nio.ByteBuffer
import java.security.KeyFactory
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECFieldFp
import java.security.spec.ECPoint
import java.security.spec.ECPublicKeySpec

/**
 * The SSH forms of the app's key. The reference is a key pair OpenSSH made
 * (`ssh-keygen -t ecdsa -b 256`): its public point, its `.pub` line and the fingerprint
 * `ssh-keygen -l` printed for it.
 */
class SshKeysTest {
    private val x = BigInteger("d3d4853b64aa4beacf2b733c19792d950f9859bfdc45e0c01d5ed8eb394feba7", 16)
    private val y = BigInteger("35bd700b3f804fed640da6b1c770d484abbc3d631a3453c7f408e1c8971232b6", 16)
    private val line = "ecdsa-sha2-nistp256 " +
        "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBNPUhTtkqkvqzytzPBl5LZUP" +
        "mFm/3EXgwB1e2Os5T+unNb1wCz+AT+1kDaaxx3DUhKu8PWMaNFPH9AjhyJcSMrY= calu-android"
    private val openSshFingerprint = "SHA256:8/U8vCG5muW5V0XZ+gtCCtajFhCKvcWsZAa27CgFaxI"

    /** The reference public key as a Java key, on the curve of a freshly made P-256 key. */
    private fun reference(): ECPublicKey {
        val curve = SoftwareIdentity().publicKey.params
        return KeyFactory.getInstance("EC").generatePublic(ECPublicKeySpec(ECPoint(x, y), curve)) as ECPublicKey
    }

    @Test
    fun theKeyLineIsTheOneOpenSshWrites() {
        assertEquals(line, authorizedKeysLine(reference()))
    }

    @Test
    fun theFingerprintIsTheOneOpenSshPrints() {
        assertEquals(openSshFingerprint, fingerprint(publicKeyBlob(reference())))
    }

    @Test
    fun aSmallCoordinateIsPaddedToItsFullWidth() {
        // The first point of the curve with a one-digit x: y is a square root of x^3 + ax + b,
        // which (p + 1) / 4 gives for this prime.
        val params = SoftwareIdentity().publicKey.params
        val p = (params.curve.field as ECFieldFp).p
        val root = p.add(BigInteger.ONE).shiftRight(2)
        val (smallX, itsY) = (1..9).firstNotNullOf { digit ->
            val x = BigInteger.valueOf(digit.toLong())
            val square = x.pow(3).add(params.curve.a.multiply(x)).add(params.curve.b).mod(p)
            val y = square.modPow(root, p)
            if (y.multiply(y).mod(p) == square) x to y else null
        }
        val spec = ECPublicKeySpec(ECPoint(smallX, itsY), params)
        val key = KeyFactory.getInstance("EC").generatePublic(spec) as ECPublicKey

        val blob = ByteBuffer.wrap(publicKeyBlob(key))
        blob.sshString()
        blob.sshString()
        val point = blob.sshString()
        assertEquals(0, blob.remaining())
        assertEquals(65, point.size)
        assertEquals(4, point[0].toInt())
        assertEquals(smallX, BigInteger(1, point.copyOfRange(1, 33)))
        assertEquals(itsY, BigInteger(1, point.copyOfRange(33, 65)))
    }

    /** Read an SSH string at the buffer's position. */
    private fun ByteBuffer.sshString(): ByteArray = ByteArray(int).also { get(it) }

    @Test
    fun aSignatureCarriesItsTypeAndTheTwoNumbers() {
        val identity = SoftwareIdentity()
        val message = "the bytes a server asks the key to sign".toByteArray()
        val der = identity.sign(message)

        val outer = ByteBuffer.wrap(sshSignature(der))
        assertEquals(KEY_TYPE, String(outer.sshString(), Charsets.US_ASCII))
        val inner = ByteBuffer.wrap(outer.sshString())
        assertEquals(0, outer.remaining())
        val r = BigInteger(inner.sshString())
        val s = BigInteger(inner.sshString())
        assertEquals(0, inner.remaining())

        assertEquals(derIntegers(der), r to s)
        // The DER form itself is a valid signature of the message, so r and s are the real ones.
        val verifier = Signature.getInstance("SHA256withECDSA")
        verifier.initVerify(identity.publicKey)
        verifier.update(message)
        assertTrue(verifier.verify(der))
    }

    @Test
    fun aNumberWithItsTopBitSetKeepsItsLeadingZero() {
        // SEQUENCE { INTEGER 0x0080, INTEGER 0x0081 }: as mpints both need the zero byte.
        val der = byteArrayOf(0x30, 0x08, 0x02, 0x02, 0x00, 0x80.toByte(), 0x02, 0x02, 0x00, 0x81.toByte())
        val outer = ByteBuffer.wrap(sshSignature(der))
        outer.sshString()
        val inner = ByteBuffer.wrap(outer.sshString())
        assertArrayEquals(byteArrayOf(0x00, 0x80.toByte()), inner.sshString())
        assertArrayEquals(byteArrayOf(0x00, 0x81.toByte()), inner.sshString())
    }

    @Test
    fun aMalformedSignatureIsRefused() {
        assertThrows(IllegalArgumentException::class.java) { derIntegers(byteArrayOf()) }
        assertThrows(IllegalArgumentException::class.java) { derIntegers(byteArrayOf(0x31, 0x00)) }
        // One INTEGER only.
        assertThrows(IllegalArgumentException::class.java) { derIntegers(byteArrayOf(0x30, 0x03, 0x02, 0x01, 0x05)) }
        // A third INTEGER.
        assertThrows(IllegalArgumentException::class.java) {
            derIntegers(byteArrayOf(0x30, 0x09, 0x02, 0x01, 0x05, 0x02, 0x01, 0x06, 0x02, 0x01, 0x07))
        }
        // A length that claims more bytes than there are.
        assertThrows(IllegalArgumentException::class.java) { derIntegers(byteArrayOf(0x30, 0x06, 0x02, 0x05, 0x01)) }
    }

    @Test
    fun theRemoteCommandStartsTheBridgeInALoginShell() {
        assertEquals(
            "exec sh -lc 'PATH=\"\$PATH:\$HOME/.local/bin\"; exec calu ide'",
            remoteCommand("calu"),
        )
        assertEquals(remoteCommand("calu"), remoteCommand("  "))
        assertEquals(
            "exec sh -lc 'PATH=\"\$PATH:\$HOME/.local/bin\"; exec /opt/it'\\''s/calu ide'",
            remoteCommand("/opt/it's/calu"),
        )
    }
}
