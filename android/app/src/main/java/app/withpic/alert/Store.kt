package app.withpic.alert

import android.content.Context
import android.net.Uri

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

    companion object {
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
