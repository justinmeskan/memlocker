package app.memlocker

import android.content.Context
import android.graphics.Typeface
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

// Small helpers, so that screens read like an outline. Only Android's own widgets are used.

fun Context.dp(value: Int) = (value * resources.displayMetrics.density).toInt()

fun Context.column(build: LinearLayout.() -> Unit) = LinearLayout(this).apply {
    orientation = LinearLayout.VERTICAL
    build()
}

fun Context.row(build: LinearLayout.() -> Unit) = LinearLayout(this).apply {
    gravity = Gravity.CENTER_VERTICAL
    build()
}

/** Adds a child that fills the width, or with a weight takes a share of the free space. */
fun <V : View> LinearLayout.child(view: V, weight: Float = 0f, gap: Int = 0): V {
    val vertical = orientation == LinearLayout.VERTICAL
    val length = if (weight > 0) 0 else WRAP_CONTENT
    val params = if (vertical) {
        LinearLayout.LayoutParams(MATCH_PARENT, length, weight)
    } else {
        LinearLayout.LayoutParams(length, WRAP_CONTENT, weight)
    }
    if (vertical) params.topMargin = context.dp(gap) else params.marginStart = context.dp(gap)
    addView(view, params)
    return view
}

fun Context.label(text: CharSequence, size: Float = 16f, bold: Boolean = false) =
    TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        if (bold) typeface = Typeface.DEFAULT_BOLD
    }

fun Context.title(text: Int) = label(getString(text), 24f, bold = true).apply {
    isAccessibilityHeading = true
}

fun Context.button(text: Int, action: () -> Unit) = Button(this).apply {
    setText(text)
    isAllCaps = false
    setOnClickListener { action() }
}

fun Context.input(hint: Int, type: Int = InputType.TYPE_CLASS_TEXT) = EditText(this).apply {
    setHint(hint)
    inputType = type
    // Ask the keyboard not to learn from what is typed into a private vault.
    imeOptions = imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
}
