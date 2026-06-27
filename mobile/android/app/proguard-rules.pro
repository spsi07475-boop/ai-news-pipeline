# ══════════════════════════════════════════════════════════════════
# Samaya Patrika — ProGuard / R8 rules
# Applies to: release (Google Play AAB) and galaxyRelease (Galaxy Store APK)
# ══════════════════════════════════════════════════════════════════

# ── Capacitor core ────────────────────────────────────────────────
# Keep all Capacitor plugin classes so the WebView bridge works
-keep class com.getcapacitor.** { *; }
-keep @com.getcapacitor.annotation.CapacitorPlugin class * { *; }
-keep class * extends com.getcapacitor.Plugin { *; }

# ── WebView JavaScript interface ──────────────────────────────────
# Prevent stripping of any @JavascriptInterface-annotated methods
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}

# ── Android WebView ───────────────────────────────────────────────
-keep class android.webkit.** { *; }

# ── Capacitor plugins in this project ─────────────────────────────
-keep class com.capacitorjs.plugins.browser.** { *; }
-keep class com.capacitorjs.plugins.splashscreen.** { *; }
-keep class com.capacitorjs.plugins.statusbar.** { *; }

# ── Samsung DeX / multi-window ────────────────────────────────────
# Keep Samsung-specific classes if present (no-op on non-Samsung)
-dontwarn com.samsung.**
-keep class com.samsung.** { *; }

# ── Keep stack traces readable in crash reports ───────────────────
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile

# ── Okio / OkHttp (used by Capacitor internally) ──────────────────
-dontwarn okio.**
-dontwarn okhttp3.**
-keep class okhttp3.** { *; }
-keep class okio.** { *; }

# ── Kotlin metadata ───────────────────────────────────────────────
-keep class kotlin.** { *; }
-keep class kotlin.Metadata { *; }
-dontwarn kotlin.**
