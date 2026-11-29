package com.example.jarvis

import java.util.Locale

/** Язык приложения: выбранный в настройках или язык Android (русский, украинский, для остальных — английский). */
object Lang {
    @Volatile private var chosen = ""

    fun set(v: String) { chosen = if (v in listOf("ru", "en", "uk")) v else "" }

    val code: String
        get() = chosen.ifEmpty {
            when (Locale.getDefault().language) { "uk" -> "uk"; "ru", "be" -> "ru"; else -> "en" }
        }

    val voice: String get() = when (code) { "uk" -> "uk-UA"; "ru" -> "ru-RU"; else -> "en-US" }

    fun t(ru: String, en: String, uk: String): String = when (code) { "ru" -> ru; "uk" -> uk; else -> en }
}
