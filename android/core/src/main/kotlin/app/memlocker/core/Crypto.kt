package app.memlocker.core

import java.security.GeneralSecurityException
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import org.bouncycastle.crypto.generators.Argon2BytesGenerator
import org.bouncycastle.crypto.params.Argon2Parameters
import org.json.JSONException
import org.json.JSONObject

// The same format as crypto.py, which explains the design. Change both or neither: interop.sh
// checks that each can read what the other writes.

/** Errors whose messages can be shown to the user. */
open class MemlockerException(message: String) : Exception(message)

class WrongPassphrase : MemlockerException("Wrong passphrase.")

class TamperedData(message: String) : MemlockerException(message)

private const val FORMAT = 1
private const val KEY_BYTES = 32
private const val NONCE_BYTES = 12
private const val TAG_BITS = 128
private const val PAD_BLOCK = 256

private val random = SecureRandom()

internal fun randomHex(bytes: Int): String = ByteArray(bytes).also(random::nextBytes).toHex()

private fun ByteArray.toHex() = joinToString("") { "%02x".format(it) }

private fun hmac(key: ByteArray, vararg parts: ByteArray): ByteArray {
    val mac = Mac.getInstance("HmacSHA256")
    mac.init(SecretKeySpec(key, "HmacSHA256"))
    parts.forEach(mac::update)
    return mac.doFinal()
}

/** HKDF-SHA256 (RFC 5869) without a salt, for one block of output, which is all we need. */
private fun subkey(key: ByteArray, purpose: String): ByteArray {
    val extracted = hmac(ByteArray(KEY_BYTES), key)
    return hmac(extracted, "memlocker/$FORMAT/$purpose".toByteArray(), byteArrayOf(1))
}

private fun aad(vaultId: String, slot: String) = "memlocker/$FORMAT/$vaultId/$slot".toByteArray()

private fun seal(key: ByteArray, plaintext: ByteArray, aad: ByteArray): ByteArray {
    val nonce = ByteArray(NONCE_BYTES).also(random::nextBytes)
    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
    cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(TAG_BITS, nonce))
    cipher.updateAAD(aad)
    return nonce + cipher.doFinal(plaintext)
}

private fun unseal(key: ByteArray, blob: ByteArray, aad: ByteArray): ByteArray {
    if (blob.size < NONCE_BYTES + TAG_BITS / 8) throw TamperedData("Encrypted data is cut short.")
    try {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        val nonce = GCMParameterSpec(TAG_BITS, blob, 0, NONCE_BYTES)
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), nonce)
        cipher.updateAAD(aad)
        return cipher.doFinal(blob, NONCE_BYTES, blob.size - NONCE_BYTES)
    } catch (_: GeneralSecurityException) {
        throw TamperedData("Encrypted data failed its integrity check.")
    }
}

/** Public vault metadata. It holds the data key only in wrapped (encrypted) form. */
data class Header(
    val vaultId: String,
    val rev: Int,
    val salt: String,
    val memoryKib: Int,
    val iterations: Int,
    val lanes: Int,
    val byPassphrase: String,
    val byRecovery: String,
    val mac: String,
) {
    fun toJson() = toJson(mac)

    /** Byte for byte what Python's json.dumps(sort_keys=True) writes, because it is signed. */
    private fun toJson(mac: String) =
        """{"by_passphrase": "$byPassphrase", "by_recovery": "$byRecovery", """ +
            """"format": $FORMAT, "iterations": $iterations, "lanes": $lanes, "mac": "$mac", """ +
            """"memory_kib": $memoryKib, "rev": $rev, "salt": "$salt", "vault_id": "$vaultId"}"""

    fun isAuthentic(dataKey: ByteArray): Boolean {
        val expected = hmac(subkey(dataKey, "header-mac"), toJson(mac = "").toByteArray()).toHex()
        return MessageDigest.isEqual(expected.toByteArray(), mac.toByteArray())
    }

    /** Returns the data key. Slow and memory-hungry on purpose. */
    fun open(passphrase: String): ByteArray {
        val parameters = Argon2Parameters.Builder(Argon2Parameters.ARGON2_id)
            .withVersion(Argon2Parameters.ARGON2_VERSION_13)
            .withSalt(Base64.getDecoder().decode(salt))
            .withMemoryAsKB(memoryKib)
            .withIterations(iterations)
            .withParallelism(lanes)
            .build()
        val wrappingKey = ByteArray(KEY_BYTES)
        Argon2BytesGenerator().apply { init(parameters) }
            .generateBytes(passphrase.toByteArray(), wrappingKey)
        val dataKey = try {
            val wrapped = Base64.getDecoder().decode(byPassphrase)
            unseal(wrappingKey, wrapped, aad(vaultId, "passphrase"))
        } catch (_: TamperedData) {
            throw WrongPassphrase()
        }
        if (!isAuthentic(dataKey)) throw TamperedData("The vault header was modified.")
        return dataKey
    }

    companion object {
        private val HEX_ID = Regex("[0-9a-f]{32}")
        private val HEX_MAC = Regex("[0-9a-f]{64}")

        fun parse(bytes: ByteArray): Header {
            val header = try {
                val json = JSONObject(String(bytes))
                if (json.getInt("format") != FORMAT) {
                    throw MemlockerException("This vault needs a newer version of memlocker.")
                }
                Header(
                    vaultId = json.getString("vault_id"),
                    rev = json.getInt("rev"),
                    salt = json.getString("salt"),
                    memoryKib = json.getInt("memory_kib"),
                    iterations = json.getInt("iterations"),
                    lanes = json.getInt("lanes"),
                    byPassphrase = json.getString("by_passphrase"),
                    byRecovery = json.getString("by_recovery"),
                    mac = json.getString("mac"),
                ).also { h ->
                    listOf(h.salt, h.byPassphrase, h.byRecovery)
                        .forEach { Base64.getDecoder().decode(it) }
                }
            } catch (_: JSONException) {
                throw TamperedData("The vault header is damaged.")
            } catch (_: IllegalArgumentException) {
                throw TamperedData("The vault header is damaged.")
            }
            // It comes from a shared folder: refuse absurd costs before spending them.
            val sane = HEX_ID.matches(header.vaultId) && HEX_MAC.matches(header.mac) &&
                header.rev >= 1 && header.memoryKib in 8 * 1024..256 * 1024 &&
                header.iterations in 1..20 && header.lanes in 1..16
            if (!sane) throw TamperedData("The vault header has values outside the allowed range.")
            return header
        }
    }
}

/** Encrypts records. Each is bound to its own id, revision and device. */
internal class RecordCipher(dataKey: ByteArray, private val vaultId: String) {
    private val key = subkey(dataKey, "records")

    private fun context(name: RecordName) =
        aad(vaultId, "record/${name.id}/${name.stamp.rev}/${name.stamp.device}")

    fun encrypt(name: RecordName, payload: ByteArray): ByteArray {
        val framed = payload.size + Int.SIZE_BYTES
        val padded = ByteArray((framed + PAD_BLOCK - 1) / PAD_BLOCK * PAD_BLOCK)
        for (i in 0 until Int.SIZE_BYTES) padded[i] = (payload.size ushr (24 - 8 * i)).toByte()
        payload.copyInto(padded, Int.SIZE_BYTES)
        return seal(key, padded, context(name))
    }

    fun decrypt(name: RecordName, blob: ByteArray): ByteArray {
        val padded = unseal(key, blob, context(name))
        var size = 0
        for (i in 0 until Int.SIZE_BYTES) size = (size shl 8) or (padded[i].toInt() and 0xff)
        return padded.copyOfRange(Int.SIZE_BYTES, Int.SIZE_BYTES + size)
    }
}
