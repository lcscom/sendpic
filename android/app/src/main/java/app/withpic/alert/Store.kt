package app.withpic.alert

import android.content.Context
import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.app.NotificationManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import org.json.JSONObject
import java.util.UUID

/** 이 폰에 남기는 값: 서버 주소, 구독 주제(비밀키), 마지막으로 받은 알림. */
class Store(c: Context) {
    private val p = c.applicationContext.getSharedPreferences("alertpic", Context.MODE_PRIVATE)
    var server: String?
        get() = p.getString("server", null)
        set(v) = p.edit().putString("server", v).apply()
    var topic: String?
        get() = p.getString("topic", null)
        set(v) = p.edit().putString("topic", v).apply()
    var lastId: String?
        get() = p.getString("last", null)
        set(v) = p.edit().putString("last", v).apply()
    var verifier: String?
        get() = p.getString("verifier", null)
        set(v) = p.edit().putString("verifier", v).apply()

    /** 서버가 이 폰을 알아보는 값. 앱을 지우면 새로 만들어진다. */
    val phoneId: String
        @Synchronized get() = p.getString("phone", null) ?: UUID.randomUUID().toString().also { p.edit().putString("phone", it).apply() }

    companion object {
        /** 연결할 때 서버에 알리는 이 폰의 상태. 알림을 못 받을 이유가 있으면 화면에 보여 준다. */
        fun state(c: Context): JSONObject {
            val nm = c.getSystemService(NotificationManager::class.java)
            return JSONObject().put("id", Store(c).phoneId).put("device", "${Build.MANUFACTURER} ${Build.MODEL}".take(40)).put("ver", c.packageManager.getPackageInfo(c.packageName, 0).versionName)
                .put("push", nm.areNotificationsEnabled()).put("battery", c.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(c.packageName))
                .put("full", Build.VERSION.SDK_INT < 34 || nm.canUseFullScreenIntent()).put("quit", lastQuit(c))
        }

        /** 앱이 비정상으로 꺼진 마지막 기록. "이유:시각" */
        private fun lastQuit(c: Context): String? {
            if (Build.VERSION.SDK_INT < 30) return null
            return c.getSystemService(ActivityManager::class.java).getHistoricalProcessExitReasons(c.packageName, 0, 5).firstNotNullOfOrNull { e ->
                when (e.reason) {
                    ApplicationExitInfo.REASON_CRASH, ApplicationExitInfo.REASON_CRASH_NATIVE, ApplicationExitInfo.REASON_INITIALIZATION_FAILURE -> "crash"
                    ApplicationExitInfo.REASON_ANR -> "anr"
                    ApplicationExitInfo.REASON_LOW_MEMORY -> "memory"
                    ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE -> "resource"
                    ApplicationExitInfo.REASON_USER_REQUESTED -> "force"
                    else -> null
                }?.let { "$it:${e.timestamp}" }
            }
        }

        /** 머리말에는 아스키만 쓸 수 있다. */
        fun header(c: Context): String = state(c).toString().map { if (it in ' '..'~') it.toString() else "\\u%04x".format(it.code) }.joinToString("")

        /** https 주소만 받는다. 도메인만 적어도 된다. 디버그 빌드는 자기 폰 안의 서버도 허용한다. */
        fun clean(input: String, debug: Boolean = false): String? {
            val t = input.trim().trimEnd('/')
            if (t.isEmpty()) return null
            val u = Uri.parse(if (t.contains("://")) t else "https://$t")
            val host = u.host ?: return null
            val ok = u.scheme == "https" || (debug && u.scheme == "http" && (host == "localhost" || host == "127.0.0.1"))
            if (!ok || !Regex("[A-Za-z0-9.-]+").matches(host) || u.userInfo != null) return null
            return u.scheme + "://" + host.lowercase() + (if (u.port > 0) ":${u.port}" else "")
        }
    }
}
