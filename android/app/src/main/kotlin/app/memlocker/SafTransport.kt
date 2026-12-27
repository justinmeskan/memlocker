package app.memlocker

import android.content.ContentResolver
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import app.memlocker.core.FolderTransport
import app.memlocker.core.MemlockerException
import app.memlocker.core.RecordName
import app.memlocker.core.Transport
import java.io.FileNotFoundException

/**
 * The sync folder, through Android's file picker. The app can reach the folder the user chose
 * and nothing else. Create a new one for every sync, because it remembers what it has listed.
 */
class SafTransport(
    private val resolver: ContentResolver,
    private val tree: Uri,
    private val unavailable: String,
) : Transport {
    private class Item(val uri: Uri, val size: Long)

    private val root = DocumentsContract.getTreeDocumentId(tree)
    private val top = children(root)
    private val records: MutableMap<RecordName, Item> by lazy {
        top[RECORDS]?.let { children(DocumentsContract.getDocumentId(it.uri)) }.orEmpty()
            .mapNotNull { (name, item) -> RecordName.parse(name)?.let { it to item } }
            .toMap(HashMap())
    }
    private val recordsFolder: Uri by lazy {
        top[RECORDS]?.uri ?: create(uri(root), Document.MIME_TYPE_DIR, RECORDS)
    }

    override fun readHeader() = top[FolderTransport.HEADER_FILE]?.let { read(it.uri) }

    override fun writeHeader(data: ByteArray) {
        val name = FolderTransport.HEADER_FILE
        write(top[name]?.uri ?: create(uri(root), "application/json", name), data)
    }

    override fun list(): Map<RecordName, Long> = records.mapValues { it.value.size }

    override fun read(name: RecordName) = records[name]?.let { read(it.uri) }

    override fun write(name: RecordName, blob: ByteArray) {
        val uri = records[name]?.uri
            ?: create(recordsFolder, "application/octet-stream", name.fileName)
        write(uri, blob)
        records[name] = Item(uri, blob.size.toLong())
    }

    override fun delete(name: RecordName) {
        val item = records.remove(name) ?: return
        try {
            DocumentsContract.deleteDocument(resolver, item.uri)
        } catch (_: FileNotFoundException) {
            // another device was faster
        }
    }

    private fun uri(documentId: String) =
        DocumentsContract.buildDocumentUriUsingTree(tree, documentId)

    private fun children(documentId: String): Map<String, Item> {
        val query = DocumentsContract.buildChildDocumentsUriUsingTree(tree, documentId)
        val columns =
            arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_SIZE)
        val found = HashMap<String, Item>()
        try {
            val cursor = resolver.query(query, columns, null, null, null)
                ?: throw MemlockerException(unavailable)
            cursor.use {
                while (it.moveToNext()) {
                    found[it.getString(1).orEmpty()] = Item(uri(it.getString(0)), it.getLong(2))
                }
            }
        } catch (_: SecurityException) { // the user took the permission back
            throw MemlockerException(unavailable)
        } catch (_: IllegalArgumentException) { // the folder was deleted
            throw MemlockerException(unavailable)
        }
        return found
    }

    private fun create(parent: Uri, type: String, name: String): Uri =
        DocumentsContract.createDocument(resolver, parent, type, name)
            ?: throw MemlockerException(unavailable)

    private fun read(uri: Uri): ByteArray? = try {
        resolver.openInputStream(uri)?.use { it.readBytes() }
    } catch (_: FileNotFoundException) {
        null
    }

    private fun write(uri: Uri, data: ByteArray) {
        val stream = resolver.openOutputStream(uri, "wt") ?: throw MemlockerException(unavailable)
        stream.use { it.write(data) }
    }

    private companion object {
        const val RECORDS = "records"
    }
}
