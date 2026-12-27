package app.memlocker.core

import java.io.File
import java.nio.file.Files
import kotlin.test.AfterTest
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

private const val PASSPHRASE = "correct horse battery staple"

class VaultTest {
    private lateinit var root: File
    private val shared get() = File(root, "shared")
    private val remote get() = FolderTransport(shared)

    @BeforeTest
    fun copyFixture() {
        root = Files.createTempDirectory("memlocker").toFile()
        // Written by the Python program: see interop.sh.
        File(checkNotNull(javaClass.getResource("/vault")).toURI()).copyRecursively(shared)
    }

    @AfterTest
    fun clean() {
        root.deleteRecursively()
    }

    private fun local(name: String) = FolderTransport(File(root, name))

    private fun join(name: String) =
        Vault.join(remote, PASSPHRASE, local(name), Vault.newDeviceId()).also { it.sync(remote) }

    private fun Vault.contents() = memories().map(Memory::content).sorted()

    private fun sharedRecords() = File(shared, "records").listFiles().orEmpty()

    @Test
    fun `reads what Python wrote`() {
        val memory = join("a").memories().single()
        assertEquals("Fixture from Python: café 東京 ☕", memory.content)
        assertEquals(listOf("one", "two"), memory.tags)
        assertEquals("work", memory.space)
        assertTrue(memory.pinned)
    }

    @Test
    fun `wrong passphrase leaves nothing behind`() {
        assertFailsWith<WrongPassphrase> {
            Vault.join(remote, "wrong horse battery staple", local("a"), Vault.newDeviceId())
        }
        assertNull(local("a").readHeader())
    }

    @Test
    fun `survives a restart and an empty folder is explained`() {
        val vault = join("a")
        vault.add("on the phone", "default", emptyList(), false)
        val again = Vault.unlock(PASSPHRASE, local("a"), Vault.newDeviceId())
        assertEquals(vault.memories(), again.memories())
        assertFailsWith<MemlockerException> {
            Vault.join(local("nothing"), PASSPHRASE, local("b"), Vault.newDeviceId())
        }
    }

    @Test
    fun `nothing readable is stored`() {
        val vault = join("a")
        vault.add("zebra swordfish", "secretspace", listOf("hushtag"), false)
        vault.sync(remote)
        val raw = root.walk().filter(File::isFile).joinToString("") { it.readText(Charsets.ISO_8859_1) }
        for (word in listOf("zebra", "secretspace", "hushtag", "Fixture")) assertFalse(word in raw)
    }

    @Test
    fun `edits and deletions travel, conflicts converge`() {
        val a = join("a")
        val b = join("b")
        val id = a.memories().single().id
        a.update(id, "A's edit", "work", emptyList(), false)
        b.update(id, "B's edit", "work", emptyList(), false)
        repeat(2) { a.sync(remote); b.sync(remote) }
        assertEquals(a.contents(), b.contents())
        assertEquals(1, sharedRecords().size)

        a.forget(id)
        a.sync(remote); b.sync(remote)
        assertEquals(emptyList(), b.contents())
        assertEquals(SyncReport(0, 0, 0), b.sync(remote))
    }

    @Test
    fun `forged, renamed and half-copied records are ignored and repaired`() {
        val vault = join("a")
        val good = sharedRecords().single()
        val name = checkNotNull(RecordName.parse(good.name))
        val newer = name.copy(stamp = Stamp(99, "0".repeat(16)))
        remote.write(newer, good.readBytes()) // a true record under a false revision
        good.writeBytes(good.readBytes().copyOf(40))
        assertEquals(SyncReport(sent = 1, received = 0, rejected = 2), vault.sync(remote))
        remote.delete(newer)
        assertEquals(vault.contents(), join("b").contents())
    }

    @Test
    fun `an old copy cannot roll back`() {
        val vault = join("a")
        val old = sharedRecords().single()
        val bytes = old.readBytes()
        val memory = vault.memories().single()
        vault.update(memory.id, "new", "work", emptyList(), false)
        vault.sync(remote)
        sharedRecords().forEach(File::delete)
        old.writeBytes(bytes)
        vault.sync(remote)
        assertEquals(listOf("new"), vault.contents())
    }

    @Test
    fun `header tampering is noticed`() {
        val text = String(checkNotNull(remote.readHeader()))
        remote.writeHeader(text.replace("\"rev\": 1", "\"rev\": 7").toByteArray())
        assertFailsWith<TamperedData> { join("a") }
        for (bad in listOf("", "{}", "[]", text.replace("65536", "99999999"), text.take(90))) {
            assertFailsWith<TamperedData>(bad) { Header.parse(bad.toByteArray()) }
        }
    }

    @Test
    fun `refuses a different vault`() {
        val vault = join("a")
        val text = String(checkNotNull(remote.readHeader()))
        val id = Header.parse(text.toByteArray()).vaultId
        remote.writeHeader(text.replace(id, "0".repeat(32)).toByteArray())
        assertFailsWith<MemlockerException> { vault.sync(remote) }
    }

    @Test
    fun `hostile file names are not records`() {
        for (name in listOf("../../x.1.y.mem", "", ".mem", "${"a".repeat(32)}.0.${"b".repeat(16)}.mem")) {
            assertNull(RecordName.parse(name))
        }
    }

    @Test
    fun `search, duplicates and limits`() {
        val vault = join("a")
        val dog = vault.add("My dog Rex likes walks", "home", listOf("pets"), false)
        vault.add("Deployments go through GitHub", "work", emptyList(), false)
        assertEquals(dog, vault.add("My dog Rex likes walks", "home", emptyList(), true))
        assertEquals(dog, vault.search("PETS").single())
        assertTrue("GitHub" in vault.search("how do I deploy?").first().content)
        assertTrue("東京" in vault.search("東京").single().content)
        assertEquals(emptyList(), vault.search("quantum"))
        assertTrue(vault.shareText(vault.memories()).indexOf("Fixture") < 60) // pinned first
        for (bad in listOf("  ", "x".repeat(8001))) {
            assertFailsWith<MemlockerException> { vault.add(bad, "home", emptyList(), false) }
        }
        assertFailsWith<MemlockerException> { vault.add("x", "", emptyList(), false) }
    }

    /** One half of interop.sh, which provides the folder and checks the result with Python. */
    @Test
    fun `live exchange with Python`() {
        val folder = System.getenv("MEMLOCKER_INTEROP")?.let(::File) ?: return
        val theirs = FolderTransport(folder)
        val vault = Vault.join(theirs, PASSPHRASE, local("live"), Vault.newDeviceId())
        vault.sync(theirs)
        fun id(text: String) = vault.memories().single { text in it.content }.id
        vault.update(id("edit me"), "edited in Kotlin 🔑 / \"quoted\"", "home", listOf("k"), true)
        vault.forget(id("delete me"))
        vault.add("born in Kotlin", "default", emptyList(), false)
        assertEquals(SyncReport(sent = 3, received = 0, rejected = 0), vault.sync(theirs))
    }
}
