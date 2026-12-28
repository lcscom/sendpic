package app.withpic.alert

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.net.Uri
import androidx.core.app.NotificationCompat
import org.json.JSONObject

data class Msg(val id: String, val event: String, val tag: String, val title: String, val body: String, val priority: Int, val click: String?, val ack: String?, val time: Long) {
    val urgent get() = priority >= 5
    val note get() = tag.hashCode()
    fun json(): String = JSONObject().put("id", id).put("event", event).put("sequence_id", tag).put("title", title).put("message", body).put("priority", priority).put("click", click).put("time", time / 1000)
        .apply { if (ack != null) put("actions", org.json.JSONArray().put(JSONObject().put("action", "http").put("url", ack))) }.toString()

    companion object {
        fun parse(s: String): Msg? {
            val o = try { JSONObject(s) } catch (e: Exception) { return null }
            val id = o.optString("id")
            if (id.isEmpty()) return null
            var ack: String? = null
            o.optJSONArray("actions")?.let { a ->
                for (i in 0 until a.length()) a.optJSONObject(i)?.let { if (it.optString("action") == "http") ack = it.optString("url") }
            }
            return Msg(id, o.optString("event"), o.optString("sequence_id", id), o.optString("title"), o.optString("message"), o.optInt("priority", 3), o.optString("click").ifEmpty { null }, ack, o.optLong("time") * 1000)
        }
    }
}

object Notify {
    const val ALARM = "alarm"
    const val WARN = "warn"
    const val INFO = "info"
    const val SERVICE = "service"
    const val SERVICE_ID = 1

    fun channels(c: Context) {
        val m = c.getSystemService(NotificationManager::class.java)
        fun add(id: String, name: String, level: Int, about: String, f: NotificationChannel.() -> Unit = {}) =
            m.createNotificationChannel(NotificationChannel(id, name, level).apply { description = about; f() })
        // 긴급 소리는 알람 음량으로 직접 재생하므로 채널 소리는 끈다
        add(ALARM, "긴급 알람", NotificationManager.IMPORTANCE_HIGH, "확인할 때까지 울립니다") {
            setSound(null, null); enableVibration(false); lockscreenVisibility = Notification.VISIBILITY_PUBLIC; setBypassDnd(true)
        }
        add(WARN, "주의 알림", NotificationManager.IMPORTANCE_HIGH, "소리와 함께 화면 위에 뜹니다") {
            setSound(android.provider.Settings.System.DEFAULT_NOTIFICATION_URI, AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_NOTIFICATION).build())
        }
        add(INFO, "정보와 채팅", NotificationManager.IMPORTANCE_DEFAULT, "")
        add(SERVICE, "연결 유지", NotificationManager.IMPORTANCE_MIN, "알림을 바로 받으려고 서버와 연결해 둡니다. 숨겨도 됩니다.") { setShowBadge(false) }
    }

    fun open(c: Context, click: String?, code: Int): PendingIntent = PendingIntent.getActivity(
        c, code, Intent(c, MainActivity::class.java).setAction("open.$code").setData(click?.let { Uri.parse(it) }).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    fun action(c: Context, kind: String, m: Msg): PendingIntent = PendingIntent.getBroadcast(
        c, (kind + m.tag).hashCode(), Intent(c, ActionReceiver::class.java).setAction(kind).putExtra("tag", m.tag).putExtra("ack", m.ack),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    fun show(c: Context, m: Msg) {
        val b = NotificationCompat.Builder(c, if (m.urgent) ALARM else if (m.priority == 4) WARN else INFO)
            .setSmallIcon(R.drawable.ic_bell).setColor(if (m.urgent) 0xFFCF2A1E.toInt() else 0xFF14171F.toInt())
            .setContentTitle(m.title).setContentText(m.body).setStyle(NotificationCompat.BigTextStyle().bigText(m.body))
            .setContentIntent(open(c, m.click, m.note)).setAutoCancel(true).setWhen(m.time).setShowWhen(true)
            .setPriority(if (m.priority >= 4) NotificationCompat.PRIORITY_MAX else if (m.priority <= 2) NotificationCompat.PRIORITY_LOW else NotificationCompat.PRIORITY_DEFAULT)
            .setSilent(m.priority <= 2)
        if (m.ack != null) b.addAction(0, "확인", action(c, ActionReceiver.ACK, m))
        if (m.urgent) {
            val full = PendingIntent.getActivity(c, m.note, AlarmActivity.intent(c, m), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            b.setCategory(NotificationCompat.CATEGORY_ALARM).setVisibility(NotificationCompat.VISIBILITY_PUBLIC).setFullScreenIntent(full, true)
                .addAction(0, "소리만 끄기", action(c, ActionReceiver.MUTE, m)).setDeleteIntent(action(c, ActionReceiver.MUTE, m))
        }
        c.getSystemService(NotificationManager::class.java).notify(m.note, b.build())
    }

    /** 이 알림이 화면에 뜰 수 있는 상태인지 */
    fun visible(c: Context, m: Msg): Boolean {
        val nm = c.getSystemService(NotificationManager::class.java)
        val ch = nm.getNotificationChannel(if (m.urgent) ALARM else if (m.priority == 4) WARN else INFO)
        return nm.areNotificationsEnabled() && ch?.importance != NotificationManager.IMPORTANCE_NONE
    }

    fun cancel(c: Context, tag: String) = c.getSystemService(NotificationManager::class.java).cancel(tag.hashCode())

    fun service(c: Context, on: Boolean): Notification = NotificationCompat.Builder(c, SERVICE)
        .setSmallIcon(R.drawable.ic_bell).setContentTitle(if (on) "알림을 받는 중" else "서버에 다시 연결하는 중").setOngoing(true)
        .setPriority(NotificationCompat.PRIORITY_MIN).setContentIntent(open(c, null, 0)).setShowWhen(false).build()
}
