package app.memlocker

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.DocumentsContract
import android.text.Editable
import android.text.InputType
import android.text.TextUtils
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.widget.BaseAdapter
import android.widget.CheckBox
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import app.memlocker.core.Memory
import app.memlocker.core.MemlockerException
import app.memlocker.core.Vault

/** The only screen holder: shows the unlock, list or editor view, whichever fits the moment. */
class MainActivity : Activity() {
    private lateinit var session: Session
    private lateinit var root: FrameLayout

    private var sharedText: String? = null // from another app, waiting for the vault to open
    private var query = ""
    private var leaveEditor: (() -> Unit)? = null // set while the editor is open
    private var draft: (() -> String)? = null // set while a new memory is being written

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        session = Session.of(this)
        hideFromRecentApps()
        root = FrameLayout(this)
        root.setOnApplyWindowInsetsListener { view, insets ->
            val types = WindowInsets.Type.systemBars() or WindowInsets.Type.ime() or
                WindowInsets.Type.displayCutout()
            val bars = insets.getInsets(types)
            val margin = dp(16)
            view.setPadding(
                bars.left + margin, bars.top + margin, bars.right + margin, bars.bottom + margin,
            )
            WindowInsets.CONSUMED
        }
        setContentView(root)
        if (savedInstanceState == null) receive(intent)
        showStart()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        receive(intent)
        // Do not throw away an open edit; the text waits until the editor closes.
        if (session.isUnlocked && leaveEditor == null) showStart()
    }

    override fun onStart() {
        super.onStart()
        session.onVisible()
        if (!session.isUnlocked) {
            // It locked itself while the user was away: offer the unsaved text again later.
            draft?.invoke()?.takeIf(String::isNotBlank)?.let { sharedText = it }
            showStart()
        }
    }

    override fun onStop() {
        super.onStop()
        session.onHidden()
    }

    @Deprecated("Deprecated in Java")
    @SuppressLint("GestureBackNavigation") // the manifest opts out of the newer back handling
    override fun onBackPressed() {
        val leave = leaveEditor
        @Suppress("DEPRECATION")
        if (leave != null) leave() else super.onBackPressed()
    }

    private fun hideFromRecentApps() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            setRecentsScreenshotEnabled(false)
        } else {
            window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }
    }

    private fun receive(intent: Intent) {
        val text = when (intent.action) {
            Intent.ACTION_SEND -> intent.getCharSequenceExtra(Intent.EXTRA_TEXT)
            Intent.ACTION_PROCESS_TEXT -> intent.getCharSequenceExtra(Intent.EXTRA_PROCESS_TEXT)
            else -> null
        }
        if (!text.isNullOrBlank()) sharedText = text.toString()
    }

    private fun show(view: View) {
        leaveEditor = null
        draft = null
        root.removeAllViews()
        root.addView(view)
    }

    private fun showStart() {
        val text = sharedText
        when {
            !session.isUnlocked -> showUnlock()
            text != null -> {
                sharedText = null
                showEditor(null, text)
            }
            else -> showList()
        }
    }

    // --- unlock -----------------------------------------------------------------------------

    private fun showUnlock() {
        val joining = !session.hasVault
        val content = column {
            child(title(if (joining) R.string.join_title else R.string.unlock_title))
            if (joining) {
                val chosen = session.folder != null
                val text = if (chosen) R.string.folder_chosen else R.string.join_text
                child(label(getString(text)), gap = 16)
                val action = if (chosen) R.string.change_folder else R.string.choose_folder
                child(button(action, ::chooseFolder), gap = 16)
                if (!chosen) return@column
            }
            val field = child(
                input(
                    R.string.passphrase,
                    InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD,
                ),
                gap = 16,
            )
            field.setAutofillHints(View.AUTOFILL_HINT_PASSWORD)
            field.imeOptions = field.imeOptions or EditorInfo.IME_ACTION_GO
            lateinit var start: () -> Unit
            val go = child(button(R.string.unlock) { start() }, gap = 8)
            start = {
                go.isEnabled = false
                go.setText(R.string.unlocking)
                session.unlock(field.text.toString()) { result ->
                    go.isEnabled = true
                    go.setText(R.string.unlock)
                    result.onSuccess {
                        showStart()
                        sync(quiet = true)
                    }.onFailure(::explain)
                }
            }
            field.setOnEditorActionListener { _, action, _ ->
                (action == EditorInfo.IME_ACTION_GO && go.isEnabled).also { if (it) start() }
            }
        }
        show(ScrollView(this).apply { addView(content) })
    }

    private fun chooseFolder() {
        // Start at the top of the shared storage, not in a folder Android refuses to hand out.
        val top = DocumentsContract.buildDocumentUri(
            "com.android.externalstorage.documents", "primary:",
        )
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
            .putExtra(DocumentsContract.EXTRA_INITIAL_URI, session.folder ?: top)
        @Suppress("DEPRECATION") // its replacement is not part of Android itself
        startActivityForResult(intent, CHOOSE_FOLDER)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        val uri: Uri = data?.data ?: return
        if (request != CHOOSE_FOLDER || result != RESULT_OK) return
        session.setFolder(uri)
        if (session.isUnlocked) sync() else showUnlock()
    }

    // --- list -------------------------------------------------------------------------------

    private var refreshList: () -> Unit = {}

    private fun showList() {
        val adapter = MemoryAdapter()
        val refresh = {
            session.use({ result: Result<List<Memory>> ->
                result.onSuccess(adapter::show).onFailure(::explain)
            }) { vault -> if (query.isBlank()) vault.memories() else vault.search(query) }
        }
        refreshList = refresh
        show(
            column {
                child(
                    row {
                        child(title(R.string.app_name), weight = 1f)
                        child(button(R.string.sync) { sync() })
                        child(button(R.string.lock) {
                            session.lock()
                            query = ""
                            showStart()
                        })
                    },
                )
                val search = child(input(R.string.search), gap = 8)
                search.setText(query)
                search.addTextChangedListener(object : TextWatcher {
                    override fun beforeTextChanged(s: CharSequence, a: Int, b: Int, c: Int) = Unit
                    override fun onTextChanged(s: CharSequence, a: Int, b: Int, c: Int) = Unit
                    override fun afterTextChanged(s: Editable) {
                        query = s.toString()
                        refresh()
                    }
                })
                val empty = label(getString(R.string.nothing_found))
                empty.gravity = Gravity.CENTER
                val list = ListView(context)
                list.adapter = adapter
                list.setOnItemClickListener { _, _, position, _ ->
                    showEditor(adapter.getItem(position))
                }
                val frame = FrameLayout(context)
                frame.addView(list)
                frame.addView(empty)
                list.emptyView = empty
                child(frame, weight = 1f, gap = 8)
                child(button(R.string.share_all) { share(adapter.memories) }, gap = 8)
                child(button(R.string.new_memory) { showEditor(null) })
            },
        )
        refresh()
    }

    private inner class MemoryAdapter : BaseAdapter() {
        var memories: List<Memory> = emptyList()
            private set

        fun show(found: List<Memory>) {
            memories = found
            notifyDataSetChanged()
        }

        override fun getCount() = memories.size
        override fun getItem(position: Int) = memories[position]
        override fun getItemId(position: Int) = position.toLong()

        override fun getView(position: Int, recycled: View?, parent: ViewGroup): View {
            val view = recycled as? LinearLayout ?: column {
                setPadding(0, dp(12), 0, dp(12))
                child(label("")).apply {
                    maxLines = 4
                    ellipsize = TextUtils.TruncateAt.END
                }
                child(label("", 13f), gap = 4).alpha = 0.7f
            }
            val memory = getItem(position)
            (view.getChildAt(0) as TextView).text = memory.content
            val marks = listOfNotNull(
                getString(R.string.pinned_mark).takeIf { memory.pinned },
                memory.space,
            ) + memory.tags.map { "#$it" }
            (view.getChildAt(1) as TextView).text = marks.joinToString(" · ")
            return view
        }
    }

    private fun share(memories: List<Memory>) {
        if (memories.isEmpty()) return toast(getString(R.string.nothing_found))
        AlertDialog.Builder(this)
            .setTitle(R.string.share_warning_title)
            .setMessage(
                resources.getQuantityString(R.plurals.share_warning, memories.size, memories.size),
            )
            .setNegativeButton(R.string.cancel, null)
            .setPositiveButton(R.string.share) { _, _ ->
                session.use({ result: Result<String> ->
                    result.onSuccess { text ->
                        val send = Intent(Intent.ACTION_SEND).setType("text/plain")
                            .putExtra(Intent.EXTRA_TEXT, text)
                        startActivity(Intent.createChooser(send, getString(R.string.share_chooser)))
                    }.onFailure(::explain)
                }) { vault -> vault.shareText(memories) }
            }
            .show()
    }

    // --- editor -----------------------------------------------------------------------------

    private fun showEditor(memory: Memory?, text: String = memory?.content.orEmpty()) {
        val multiline = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or
            InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
        val content = input(R.string.content, multiline)
        content.minLines = 4
        content.gravity = Gravity.TOP or Gravity.START
        val space = input(R.string.space)
        val tags = input(R.string.tags)
        val pinned = CheckBox(this)
        pinned.setText(R.string.pinned)

        content.setText(text)
        space.setText(memory?.space ?: Vault.DEFAULT_SPACE)
        tags.setText(memory?.tags.orEmpty().joinToString(", "))
        pinned.isChecked = memory?.pinned == true

        fun values() = listOf(content.text, space.text, tags.text, pinned.isChecked)
            .map(Any::toString)
        val before = values()

        val form = column {
            child(title(if (memory == null) R.string.new_memory else R.string.edit_memory))
            child(content, gap = 16)
            child(space, gap = 8)
            child(tags, gap = 8)
            child(pinned, gap = 8)
            child(button(R.string.save) {
                val newContent = content.text.toString()
                val newSpace = space.text.toString()
                val newTags = tags.text.split(',').map(String::trim).filter(String::isNotEmpty)
                val isPinned = pinned.isChecked
                change { vault ->
                    if (memory == null) {
                        vault.add(newContent, newSpace, newTags, isPinned)
                    } else {
                        vault.update(memory.id, newContent, newSpace, newTags, isPinned)
                    }
                }
            }, gap = 16)
            if (memory != null) {
                child(button(R.string.share) { share(listOf(memory)) })
                child(button(R.string.forget) {
                    confirm(R.string.forget_question, R.string.forget) {
                        change { vault -> vault.forget(memory.id) }
                    }
                })
            }
        }
        show(ScrollView(this).apply { addView(form) })
        if (memory == null) draft = { content.text.toString() }
        leaveEditor = {
            // Text that came from another app counts as unsaved, even if nobody touched it.
            if (values() == before && (memory != null || text.isEmpty())) {
                showStart()
            } else {
                confirm(R.string.discard_question, R.string.discard, ::showStart)
            }
        }
    }

    /** Change the vault, return to the list and pass the change on to the sync folder. */
    private fun change(action: (Vault) -> Unit) {
        session.use({ result: Result<Unit> ->
            result.onSuccess {
                showStart()
                sync(quiet = true)
            }.onFailure(::explain)
        }, action)
    }

    // --- shared -----------------------------------------------------------------------------

    private fun sync(quiet: Boolean = false) {
        session.sync { result ->
            result.onSuccess { report ->
                if (report.received > 0 && session.isUnlocked && leaveEditor == null) refreshList()
                if (report.rejected > 0) {
                    toast(
                        getString(
                            R.string.synced_damaged, report.sent, report.received, report.rejected,
                        ),
                    )
                } else if (!quiet) {
                    toast(getString(R.string.synced, report.sent, report.received))
                }
            }.onFailure { error ->
                if (quiet) {
                    toast(getString(R.string.sync_failed, message(error)))
                } else {
                    explain(error, canChooseFolder = true)
                }
            }
        }
    }

    private fun explain(error: Throwable) = explain(error, canChooseFolder = false)

    private fun explain(error: Throwable, canChooseFolder: Boolean) {
        if (isFinishing) return
        if (!session.isUnlocked && error is IllegalStateException) return showUnlock()
        val dialog = AlertDialog.Builder(this).setMessage(message(error))
            .setPositiveButton(android.R.string.ok, null)
        if (canChooseFolder) {
            dialog.setNeutralButton(R.string.change_folder) { _, _ -> chooseFolder() }
        }
        dialog.show()
    }

    private fun message(error: Throwable): String = when (error) {
        is MemlockerException -> error.message.orEmpty()
        is OutOfMemoryError -> getString(R.string.out_of_memory)
        else -> getString(R.string.unexpected, error.message ?: error.javaClass.simpleName)
    }

    private fun confirm(question: Int, action: Int, then: () -> Unit) {
        AlertDialog.Builder(this).setMessage(question)
            .setNegativeButton(R.string.cancel, null)
            .setPositiveButton(action) { _, _ -> then() }
            .show()
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()

    private companion object {
        const val CHOOSE_FOLDER = 1
    }
}
