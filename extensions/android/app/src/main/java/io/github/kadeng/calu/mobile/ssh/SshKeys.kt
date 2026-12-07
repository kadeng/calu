package io.github.kadeng.calu.mobile.ssh

import java.io.ByteArrayOutputStream
import java.math.BigInteger
import java.security.MessageDigest
import java.security.interfaces.ECPublicKey
import java.util.Base64

/** The SSH name of the app's key type: ECDSA on the curve NIST P-256 (RFC 5656). */
const val KEY_TYPE = "ecdsa-sha2-nistp256"

/** The comment at the end of the public key line the app shows. */
const val KEY_COMMENT = "calu-android"

private const val CURVE = "nistp256"
private const val COORDINATE_BYTES = 32

/**
 * The SSH wire form of a P-256 public key (RFC 5656, section 3.1): the key type, the curve's
 * name and the uncompressed point, each as an SSH string.
 *
 * @param key A public key on the curve P-256. Another curve gives a blob no server accepts.
 * @return The blob that `authorized_keys` holds in Base64 and that a fingerprint is taken of.
 */
fun publicKeyBlob(key: ECPublicKey): ByteArray {
    val point = ByteArrayOutputStream()
    point.write(4)
    point.write(fixedWidth(key.w.affineX))
    point.write(fixedWidth(key.w.affineY))
    val blob = ByteArrayOutputStream()
    blob.writeSshString(KEY_TYPE.toByteArray(Charsets.US_ASCII))
    blob.writeSshString(CURVE.toByteArray(Charsets.US_ASCII))
    blob.writeSshString(point.toByteArray())
    return blob.toByteArray()
}

/**
 * The line a person appends to `~/.ssh/authorized_keys` on the server.
 *
 * @param key A public key on the curve P-256.
 * @return "ecdsa-sha2-nistp256 <Base64 of the blob> calu-android", without a newline.
 */
fun authorizedKeysLine(key: ECPublicKey): String =
    "$KEY_TYPE ${Base64.getEncoder().encodeToString(publicKeyBlob(key))} $KEY_COMMENT"

/**
 * The fingerprint of a key as OpenSSH prints it.
 *
 * @param blob The SSH wire form of a public key, of the app's or of a server's.
 * @return "SHA256:" and the Base64 of the blob's SHA-256 without padding.
 */
fun fingerprint(blob: ByteArray): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(blob)
    return "SHA256:" + Base64.getEncoder().withoutPadding().encodeToString(digest)
}

/**
 * Turn an ECDSA signature from its DER form, as `java.security.Signature` returns it, into the
 * SSH form (RFC 5656, section 3.1.2): the key type, then r and s as two mpints in one string.
 *
 * @param der A DER SEQUENCE of the two INTEGERs r and s.
 * @return The signature as an SSH public key authentication request carries it.
 * @throws IllegalArgumentException if [der] is no such sequence.
 */
fun sshSignature(der: ByteArray): ByteArray {
    val (r, s) = derIntegers(der)
    val both = ByteArrayOutputStream()
    both.writeSshString(r.toByteArray())
    both.writeSshString(s.toByteArray())
    val signature = ByteArrayOutputStream()
    signature.writeSshString(KEY_TYPE.toByteArray(Charsets.US_ASCII))
    signature.writeSshString(both.toByteArray())
    return signature.toByteArray()
}

/**
 * Read the two INTEGERs of a DER-encoded ECDSA signature.
 *
 * @param der The signature in DER form.
 * @return The values r and s.
 * @throws IllegalArgumentException if [der] is not a SEQUENCE of exactly two INTEGERs.
 */
internal fun derIntegers(der: ByteArray): Pair<BigInteger, BigInteger> {
    var at = 0

    fun byte(): Int {
        require(at < der.size) { "the signature ends early" }
        return der[at++].toInt() and 0xff
    }

    fun length(): Int {
        val first = byte()
        if (first < 0x80) return first
        val count = first and 0x7f
        require(count in 1..2) { "a length of $count bytes is not one of an ECDSA signature" }
        var value = 0
        repeat(count) { value = (value shl 8) or byte() }
        return value
    }

    fun integer(): BigInteger {
        require(byte() == 0x02) { "the signature holds something else than an INTEGER" }
        val size = length()
        require(size > 0 && at + size <= der.size) { "an INTEGER of the signature is cut off" }
        val value = BigInteger(der.copyOfRange(at, at + size))
        at += size
        return value
    }

    require(byte() == 0x30) { "the signature is no DER SEQUENCE" }
    require(length() == der.size - at) { "the signature's length does not match its content" }
    val r = integer()
    val s = integer()
    require(at == der.size) { "the signature holds more than two INTEGERs" }
    return r to s
}

/** A coordinate of a P-256 point as exactly 32 bytes, big-endian. */
private fun fixedWidth(coordinate: BigInteger): ByteArray {
    val bytes = coordinate.toByteArray()
    val out = ByteArray(COORDINATE_BYTES)
    val take = minOf(bytes.size, COORDINATE_BYTES)
    // toByteArray() gives a leading zero for a value with its top bit set, and fewer bytes for a small one.
    System.arraycopy(bytes, bytes.size - take, out, COORDINATE_BYTES - take, take)
    return out
}

/** Append an SSH string: a 32-bit big-endian length, then the bytes. */
private fun ByteArrayOutputStream.writeSshString(bytes: ByteArray) {
    write(bytes.size ushr 24)
    write(bytes.size ushr 16)
    write(bytes.size ushr 8)
    write(bytes.size)
    write(bytes)
}
