package app.memlocker

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import app.memlocker.core.FolderTransport
import app.memlocker.core.SyncReport
import app.memlocker.core.Vault
import java.io.File
import java.util.concurrent.Executors

/**
 * The vault while the app is running. All work happens on one background thread. The key lives
 * only in this process's memory, and is dropped five minutes after the app leaves the screen.
 */
class Session(private val context: Context) {
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val settings = context.getSharedPreferences("settings", Context.MODE_PRIVATE)
    private val local = FolderTransport(File(context.filesDir, "vault"))
    private val autoLock = Runnable(::lock)

    @Volatile
    private var vault: Vault? = null

    val isUnlocked get() = vault != null
    val hasVault get() = local.readHeader() != null
    val folder: Uri? get() = settings.getString(FOLDER, null)?.let(Uri::parse)

    private val device: String
        get() = settings.getString(DEVICE, null) ?: Vault.newDeviceId().also {
            settings.edit().putString(DEVICE, it).apply()
        }

    fun setFolder(uri: Uri) {
        val access =
            Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
        context.contentResolver.takePersistableUriPermission(uri, access)
        settings.edit().putString(FOLDER, uri.toString()).apply()
    }

    /** Opens this phone's copy, or makes one from the sync folder the first time. */
    fun unlock(passphrase: String, done: (Result<Unit>) -> Unit) = background(done) {
        vault = if (hasVault) {
            Vault.unlock(passphrase, local, device)
        } else {
            Vault.join(remote(), passphrase, local, device)
        }
    }

    fun <T> use(done: (Result<T>) -> Unit, action: (Vault) -> T) = background(done) {
        action(checkNotNull(vault) { "locked" })
    }

    fun sync(done: (Result<SyncReport>) -> Unit) = use(done) { it.sync(remote()) }

    fun lock() {
        vault = null
    }

    fun onVisible() = main.removeCallbacks(autoLock)

    fun onHidden() {
        main.postDelayed(autoLock, AUTO_LOCK_MS)
    }

    private fun remote() = SafTransport(
        context.contentResolver,
        checkNotNull(folder) { "no folder" },
        context.getString(R.string.folder_gone),
    )

    private fun <T> background(done: (Result<T>) -> Unit, action: () -> T) {
        worker.execute {
            val result = try {
                Result.success(action())
            } catch (error: Exception) {
                Result.failure(error)
            } catch (error: OutOfMemoryError) { // Argon2 needs 64 MB at once
                Result.failure(error)
            }
            main.post { done(result) }
        }
    }

    companion object {
        private const val AUTO_LOCK_MS = 5 * 60 * 1000L
        private const val FOLDER = "folder"
        private const val DEVICE = "device"

        // It holds only the application context, which lives as long as the process.
        @android.annotation.SuppressLint("StaticFieldLeak")
        private var instance: Session? = null

        /** Shared, so that the vault stays open when Android recreates the activity. */
        fun of(context: Context): Session =
            instance ?: Session(context.applicationContext).also { instance = it }
    }
}
