package app.memlocker.core

import java.io.File

/** Orders versions of one record: the highest revision wins, and the device id breaks ties. */
data class Stamp(val rev: Long, val device: String) : Comparable<Stamp> {
    override fun compareTo(other: Stamp) = compareValuesBy(this, other, Stamp::rev, Stamp::device)
}

data class RecordName(val id: String, val stamp: Stamp) {
    val fileName get() = "$id.${stamp.rev}.${stamp.device}.mem"

    companion object {
        private val PATTERN = Regex("([0-9a-f]{32})\\.([1-9][0-9]{0,11})\\.([0-9a-f]{16})\\.mem")

        /** Null for anything but an exact name, so a hostile one cannot point elsewhere. */
        fun parse(fileName: String): RecordName? =
            PATTERN.matchEntire(fileName)?.destructured?.let { (id, rev, device) ->
                RecordName(id, Stamp(rev.toLong(), device))
            }
    }
}

/** Moves opaque bytes. The same interface as in sync.py: it needs no keys. */
interface Transport {
    fun readHeader(): ByteArray?
    fun writeHeader(data: ByteArray)

    /** Every stored version, with its size in bytes. */
    fun list(): Map<RecordName, Long>

    /** Null if it has disappeared in the meantime. */
    fun read(name: RecordName): ByteArray?
    fun write(name: RecordName, blob: ByteArray)
    fun delete(name: RecordName)
}

/** The folder layout of sync.py on an ordinary file system. The phone's own copy uses it too. */
class FolderTransport(private val root: File) : Transport {
    private val records = File(root, "records")

    override fun readHeader() = File(root, HEADER_FILE).takeIf(File::isFile)?.readBytes()

    override fun writeHeader(data: ByteArray) = replace(File(root, HEADER_FILE), data)

    override fun list(): Map<RecordName, Long> = records.listFiles().orEmpty()
        .mapNotNull { file -> RecordName.parse(file.name)?.let { it to file.length() } }
        .toMap()

    override fun read(name: RecordName) =
        File(records, name.fileName).takeIf(File::isFile)?.readBytes()

    override fun write(name: RecordName, blob: ByteArray) =
        replace(File(records, name.fileName), blob)

    override fun delete(name: RecordName) {
        File(records, name.fileName).delete()
    }

    /** Write to one side and rename, so that a crash never leaves half a file. */
    private fun replace(file: File, data: ByteArray) {
        file.parentFile?.mkdirs()
        val temporary = File(file.parentFile, ".${file.name}.tmp")
        temporary.outputStream().use {
            it.write(data)
            it.fd.sync()
        }
        if (!temporary.renameTo(file)) throw MemlockerException("Could not write ${file.name}.")
    }

    companion object {
        const val HEADER_FILE = "vault.json"
    }
}
