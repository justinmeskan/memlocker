package app.memlocker.core

import java.util.Locale
import kotlin.math.ln

// BM25 keyword ranking, as in search.py.

private val WORD = Regex("[\\p{L}\\p{M}\\p{N}_]+")
private const val K1 = 1.2
private const val B = 0.75

internal fun tokenize(text: String): Map<String, Int> =
    WORD.findAll(text.lowercase(Locale.ROOT)).map { it.value }.groupingBy { it }.eachCount()

private fun frequency(term: String, words: Map<String, Int>): Double {
    words[term]?.let { return it.toDouble() }
    val partial = if (term.all { it.code < 128 }) {
        term.length >= 3 &&
            words.keys.any { it.startsWith(term) || (it.length >= 4 && term.startsWith(it)) }
    } else {
        words.keys.any { term in it } // languages written without spaces
    }
    return if (partial) 0.5 else 0.0
}

/** Ids of matching documents, best first. */
internal fun rank(query: String, documents: Map<String, Map<String, Int>>): List<String> {
    if (documents.isEmpty()) return emptyList()
    val lengths = documents.mapValues { it.value.values.sum() }
    val average = lengths.values.average().takeIf { it > 0 } ?: 1.0
    val scores = HashMap<String, Double>()
    for (term in tokenize(query).keys) {
        val hits = documents.mapValues { frequency(term, it.value) }.filterValues { it > 0 }
        val rarity = ln(1 + (documents.size - hits.size + 0.5) / (hits.size + 0.5))
        for ((id, count) in hits) {
            val norm = count + K1 * (1 - B + B * lengths.getValue(id) / average)
            scores.merge(id, rarity * count * (K1 + 1) / norm, Double::plus)
        }
    }
    return scores.entries.sortedWith(
        compareByDescending<Map.Entry<String, Double>> { it.value }.thenBy { it.key },
    ).map { it.key }
}
