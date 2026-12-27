package app.memlocker.core

import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import org.json.JSONArray
import org.json.JSONObject

data class Memory(
    val id: String,
    val content: String,
    val space: String,
    val tags: List<String>,
    val pinned: Boolean,
    val createdAt: String,
    val updatedAt: String,
)

data class SyncReport(val sent: Int, val received: Int, val rejected: Int)

/**
 * An unlocked vault: vault.py for the phone. The key exists only inside this object, so locking
 * means letting go of it. Not thread-safe; the app uses it from one background thread.
 */
class Vault private constructor(
    private val local: Transport,
    private val device: String,
    private var header: Header,
    private val dataKey: ByteArray,
) {
    private class Entry(val stamp: Stamp, val memory: Memory?, val words: Map<String, Int>)

    private val cipher = RecordCipher(dataKey, header.vaultId)
    private val entries = HashMap<String, Entry>()

    init {
        for (names in local.list().keys.groupBy(RecordName::id).values) {
            for (name in names.sortedByDescending(RecordName::stamp)) {
                // A damaged file is skipped here, and the next sync brings back a good copy.
                val decoded = decode(name, local.read(name)) ?: continue
                remember(name, decoded.memory)
                break
            }
        }
    }

    // --- memories ---------------------------------------------------------------------------

    /** Newest first. */
    fun memories(): List<Memory> = entries.values.mapNotNull(Entry::memory)
        .sortedWith(compareByDescending(Memory::updatedAt).thenByDescending(Memory::id))

    fun search(query: String): List<Memory> {
        val live = entries.filterValues { it.memory != null }
        return rank(query, live.mapValues { it.value.words }).mapNotNull { live[it]?.memory }
    }

    fun add(content: String, space: String, tags: List<String>, pinned: Boolean): Memory {
        val now = now()
        val memory = Memory(
            randomHex(16), checkContent(content), checkName("space", space), checkTags(tags),
            pinned, now, now,
        )
        memories().find { it.content == memory.content && it.space == memory.space }
            ?.let { return it }
        store(RecordName(memory.id, Stamp(1, device)), memory)
        return memory
    }

    fun update(
        id: String, content: String, space: String, tags: List<String>, pinned: Boolean,
    ): Memory {
        val memory = existing(id).copy(
            content = checkContent(content),
            space = checkName("space", space),
            tags = checkTags(tags),
            pinned = pinned,
            updatedAt = now(),
        )
        store(next(id), memory)
        return memory
    }

    /** Leaves an encrypted, empty marker, so that other devices delete the memory too. */
    fun forget(id: String) {
        existing(id)
        store(next(id), null)
    }

    /** Text to paste into an AI app: pinned memories first, then the newest. */
    fun shareText(memories: List<Memory>): String =
        "Some notes about me, for context:\n\n" + memories.sortedByDescending(Memory::pinned)
            .joinToString("\n") { "- ${it.content.replace("\n", "\n  ")}" }

    // --- sync -------------------------------------------------------------------------------

    /** The same algorithm as sync.py. Safe to repeat or interrupt. */
    fun sync(remote: Transport): SyncReport {
        syncHeader(remote)
        var sent = 0
        var received = 0
        var rejected = 0
        val theirs = remote.list()
        val versions = theirs.keys.groupBy(RecordName::id)

        for (id in entries.keys + versions.keys) {
            val mine = entries[id]?.let { RecordName(id, it.stamp) }
            var newest = mine
            var remoteIsCurrent = false
            for (name in versions[id].orEmpty().sortedByDescending(RecordName::stamp)) {
                if (mine != null && name.stamp < mine.stamp) break
                if (name == mine) {
                    // Every read is slow on a phone. A half-copied file has the wrong size.
                    if (theirs[name] == local.read(name)?.size?.toLong()) {
                        remoteIsCurrent = true
                        break
                    }
                    rejected++
                    continue
                }
                val blob = remote.read(name) ?: continue
                val decoded = decode(name, blob)
                if (decoded == null) {
                    rejected++
                    continue
                }
                save(name, blob, decoded.memory)
                newest = name
                received++
                remoteIsCurrent = true
                break
            }
            if (mine != null && !remoteIsCurrent) {
                local.read(mine)?.let {
                    remote.write(mine, it)
                    sent++
                }
            }
            versions[id].orEmpty().filter { newest != null && it.stamp < newest.stamp }
                .forEach(remote::delete)
        }
        return SyncReport(sent, received, rejected)
    }

    private fun syncHeader(remote: Transport) {
        val theirs = try {
            remote.readHeader()?.let(Header::parse)
        } catch (_: TamperedData) {
            null // half-copied: replace it with ours
        }
        if (theirs != null) {
            if (theirs.vaultId != header.vaultId) {
                throw MemlockerException("That folder holds a different vault.")
            }
            if (theirs.isAuthentic(dataKey)) {
                if (theirs.rev > header.rev) {
                    local.writeHeader(theirs.toJson().toByteArray())
                    header = theirs
                }
                if (theirs.rev >= header.rev) return
            }
        }
        remote.writeHeader(header.toJson().toByteArray())
    }

    // --- internals --------------------------------------------------------------------------

    private class Decoded(val memory: Memory?)

    private fun existing(id: String) =
        entries[id]?.memory ?: throw MemlockerException("That memory no longer exists.")

    private fun next(id: String) =
        RecordName(id, Stamp(entries.getValue(id).stamp.rev + 1, device))

    private fun store(name: RecordName, memory: Memory?) {
        val json = JSONObject()
        if (memory == null) {
            json.put("deleted", true)
        } else {
            json.put("content", memory.content)
            json.put("space", memory.space)
            json.put("tags", JSONArray(memory.tags))
            json.put("pinned", memory.pinned)
            json.put("created_at", memory.createdAt)
            json.put("updated_at", memory.updatedAt)
        }
        save(name, cipher.encrypt(name, json.toString().toByteArray()), memory)
    }

    private fun save(name: RecordName, blob: ByteArray, memory: Memory?) {
        val old = entries[name.id]?.stamp
        local.write(name, blob)
        remember(name, memory)
        if (old != null && old != name.stamp) local.delete(RecordName(name.id, old))
    }

    private fun remember(name: RecordName, memory: Memory?) {
        val text = memory?.let { "${it.content} ${it.tags.joinToString(" ")}" }.orEmpty()
        entries[name.id] = Entry(name.stamp, memory, tokenize(text))
    }

    /** Null if the data is missing, damaged or forged. */
    private fun decode(name: RecordName, blob: ByteArray?): Decoded? {
        val payload = try {
            cipher.decrypt(name, blob ?: return null)
        } catch (_: TamperedData) {
            return null
        }
        val json = JSONObject(String(payload))
        if (json.optBoolean("deleted")) return Decoded(null)
        val tags = json.getJSONArray("tags")
        return Decoded(
            Memory(
                id = name.id,
                content = json.getString("content"),
                space = json.getString("space"),
                tags = List(tags.length(), tags::getString),
                pinned = json.getBoolean("pinned"),
                createdAt = json.getString("created_at"),
                updatedAt = json.getString("updated_at"),
            ),
        )
    }

    companion object {
        const val MAX_CONTENT = 8000
        const val DEFAULT_SPACE = "default"
        private const val MAX_TAGS = 20
        private val NAME = Regex("[\\p{L}\\p{N}_][\\p{L}\\p{N}_ .:/-]{0,63}")
        private val TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ssxxx")

        fun newDeviceId(): String = randomHex(8)

        /** Set up this device from a folder that another device has synced to. */
        fun join(remote: Transport, passphrase: String, local: Transport, device: String): Vault {
            val header = Header.parse(
                remote.readHeader() ?: throw MemlockerException(
                    "There is no vault in that folder. On your computer, run `memlocker sync` " +
                        "with it first.",
                ),
            )
            val dataKey = header.open(passphrase)
            local.writeHeader(header.toJson().toByteArray())
            return Vault(local, device, header, dataKey)
        }

        fun unlock(passphrase: String, local: Transport, device: String): Vault {
            val header = Header.parse(
                local.readHeader() ?: throw MemlockerException("There is no vault on this phone."),
            )
            return Vault(local, device, header, header.open(passphrase))
        }

        private fun now() = OffsetDateTime.now(ZoneOffset.UTC).format(TIME)

        private fun checkContent(content: String): String {
            val text = content.trim()
            if (text.isEmpty()) throw MemlockerException("A memory cannot be empty.")
            if (text.codePointCount(0, text.length) > MAX_CONTENT) {
                throw MemlockerException("A memory holds at most $MAX_CONTENT characters.")
            }
            return text
        }

        private fun checkName(kind: String, name: String): String {
            val text = name.trim()
            if (!NAME.matches(text)) {
                throw MemlockerException(
                    "Invalid $kind \"$text\": use 1-64 letters, digits, spaces or . : / _ -",
                )
            }
            return text
        }

        private fun checkTags(tags: List<String>): List<String> {
            val unique = tags.map { checkName("tag", it) }.distinct()
            if (unique.size > MAX_TAGS) throw MemlockerException("Use at most $MAX_TAGS tags.")
            return unique
        }
    }
}
