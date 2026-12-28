package app.withpic.alert

import android.app.AlarmManager
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import androidx.core.content.ContextCompat
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.io.IOException
import java.util.concurrent.TimeUnit

/** 서버와 웹소켓 하나를 유지한다. 끊기면 다시 붙고, 그 사이에 온 알림은 서버가 이어서 보내 준다. */
class PushService : Service() {
    private lateinit var store: Store
    private val main = Handler(Looper.getMainLooper())
    private var socket: WebSocket? = null
    private var target: String? = null
    private var tries = 0
    private var lock: PowerManager.WakeLock? = null
    private val retry = Runnable { connect() }
    private val network = object : ConnectivityManager.NetworkCallback() {
        // 와이파이와 LTE가 바뀌면 옛 연결은 죽은 채 남으므로 바로 새로 붙는다
        override fun onAvailable(n: Network) { main.post { tries = 0; drop(); connect() } }
    }

    override fun onBind(i: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        store = Store(this)
        Notify.channels(this)
        foreground()
        lock = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "alertpic:push").apply { setReferenceCounted(false) }
        getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(network)
        Alarm.resume(this)
    }

    private fun foreground() {
        val n = Notify.service(this, connected)
        if (Build.VERSION.SDK_INT >= 34) startForeground(Notify.SERVICE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE) else startForeground(Notify.SERVICE_ID, n)
    }

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        foreground()
        watchdog()
        if (store.server == null || store.topic == null) { stopSelf(); return START_NOT_STICKY }
        connect()
        return START_STICKY
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        try { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(network) } catch (e: IllegalArgumentException) { }
        drop()
        lock?.release()
        super.onDestroy()
    }

    private fun drop() { val s = socket; socket = null; s?.cancel(); state(false) }

    private fun state(on: Boolean) {
        if (connected == on) return
        connected = on
        getSystemService(NotificationManager::class.java).notify(Notify.SERVICE_ID, Notify.service(this, on))
        tellUi(this)
    }

    private fun connect() {
        main.removeCallbacks(retry)
        val server = store.server ?: return
        val topic = store.topic ?: return
        val key = "$server/$topic"
        if (socket != null && target == key) return
        drop()
        target = key
        lock?.acquire(30_000)
        val req = Request.Builder().url("$server/$topic/ws?since=${store.lastId ?: "none"}").header("X-Alertpic", Store.header(this)).build()
        socket = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(s: WebSocket, r: Response) { main.post { if (s === socket) { tries = 0; state(true); lock?.release() } } }
            override fun onMessage(s: WebSocket, text: String) {
                lock?.acquire(10_000)
                main.post { if (s === socket) receive(text) }
            }
            override fun onClosing(s: WebSocket, code: Int, reason: String) { s.close(1000, null); main.post { gone(s, 0) } }
            override fun onFailure(s: WebSocket, t: Throwable, r: Response?) { Log.i(TAG, "연결 끊김: ${t.message} ${r?.code}"); main.post { gone(s, r?.code ?: 0) } }
        })
    }

    private fun gone(s: WebSocket, code: Int) {
        if (s !== socket) return
        socket = null
        state(false)
        lock?.release()
        // 403은 구독 주소가 바뀐 경우. 앱을 열면 새 주소를 받아 온다.
        val wait = if (code == 403) 900 else WAIT[minOf(tries++, WAIT.size - 1)]
        main.removeCallbacks(retry)
        main.postDelayed(retry, wait * 1000L)
    }

    private fun receive(text: String) {
        val m = Msg.parse(text) ?: return
        if (m.event != "message" && m.event != "message_clear") return
        if (m.id == store.lastId) return
        store.lastId = m.id
        // 화면에 띄운 뒤에야 도착했다고 알린다. 알림이 꺼진 폰은 알리지 않아 서버가 다음 사람을 부른다.
        if (deliver(this, m) && Regex("[ad]\\d+").matches(m.tag)) socket?.send("got ${m.tag}")
    }

    // 절전으로 앱이 멈춘 경우를 대비해 15분마다 깨어나 연결을 확인한다
    private fun watchdog() {
        val pi = PendingIntent.getBroadcast(this, 7, Intent(this, ActionReceiver::class.java).setAction(ActionReceiver.CHECK), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        getSystemService(AlarmManager::class.java).setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + 15 * 60_000, pi)
    }

    companion object {
        private const val TAG = "alertpic"
        private val WAIT = intArrayOf(1, 2, 5, 10, 30, 60, 120)
        @Volatile var connected = false
        const val STATE = "app.withpic.alert.STATE"
        /** 화면 프로세스에 연결 상태를 알린다 */
        fun tellUi(c: Context) = c.sendBroadcast(Intent(STATE).setPackage(c.packageName).putExtra("connected", connected))
        val client: OkHttpClient by lazy { OkHttpClient.Builder().connectTimeout(10, TimeUnit.SECONDS).readTimeout(0, TimeUnit.MILLISECONDS).pingInterval(90, TimeUnit.SECONDS).followRedirects(false).build() }

        fun start(c: Context) {
            val s = Store(c)
            if (s.server == null || s.topic == null) return
            try { ContextCompat.startForegroundService(c, Intent(c, PushService::class.java)) } catch (e: IllegalStateException) { Log.w(TAG, "백그라운드에서 시작할 수 없음: ${e.message}") }
        }

        /** 사용자에게 실제로 보였으면 true */
        fun deliver(c: Context, m: Msg): Boolean {
            if (m.event == "message_clear") { Alarm.stop(m.tag); Notify.cancel(c, m.tag); AlarmActivity.closed(m.tag); return false }
            Notify.show(c, m)
            // 꺼져 있던 사이에 온 오래된 긴급 알림은 목록에만 띄운다
            if (m.urgent && System.currentTimeMillis() - m.time < 15 * 60_000) { Store(c).ringing = m.json(); Alarm.start(c, m.tag) } else if (!m.urgent) { Alarm.stop(m.tag); AlarmActivity.closed(m.tag) }
            return Notify.visible(c, m)
        }

        /** 알림의 확인 버튼. 우리 서버 주소일 때만 보내고, 실패하면 두 번 더 시도한다. */
        fun ack(c: Context, url: String, left: Int = 2, done: (Boolean) -> Unit) {
            val server = Store(c).server
            if (server == null || !url.startsWith("$server/")) return done(false)
            client.newCall(Request.Builder().url(url).post(ByteArray(0).toRequestBody()).build()).enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) { if (left > 0) Handler(Looper.getMainLooper()).postDelayed({ ack(c, url, left - 1, done) }, 1500) else done(false) }
                override fun onResponse(call: Call, response: Response) { response.use { done(it.isSuccessful) } }
            })
        }
    }
}

class ActionReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        when (i.action) {
            CHECK -> return PushService.start(c)
            ASK -> return PushService.tellUi(c)
            TEST -> { PushService.deliver(c, Msg("test", "message", "test", "긴급 · 알람 시험", "무음에서도 이렇게 울립니다.", 5, null, null, System.currentTimeMillis())); return }
            LINK, UNLINK -> {
                val s = Store(c)
                val server = i.getStringExtra("server")
                val topic = i.getStringExtra("topic")
                if (server != s.server || topic != s.topic) { s.server = server; s.topic = topic; s.lastId = null }
                if (i.action == LINK) PushService.start(c) else { c.stopService(Intent(c, PushService::class.java)); Alarm.stopAll(); c.getSystemService(NotificationManager::class.java).cancelAll() }
                return
            }
        }
        val tag = i.getStringExtra("tag") ?: return
        Alarm.stop(tag)
        AlarmActivity.closed(tag)
        val url = i.getStringExtra("ack")
        if (i.action != ACK || url == null) return
        val wait = goAsync()
        PushService.ack(c.applicationContext, url) { ok ->
            if (ok) Notify.cancel(c, tag) else Notify.show(c, Msg("x", "message", tag, "확인을 보내지 못했습니다", "앱을 열어 다시 확인하세요.", 4, null, null, System.currentTimeMillis()))
            wait.finish()
        }
    }
    companion object {
        const val ACK = "ack"
        const val MUTE = "mute"
        const val CHECK = "check"
        const val ASK = "ask"
        const val TEST = "test"
        const val LINK = "link"
        const val UNLINK = "unlink"
        /** 화면에서 수신 쪽에 시키는 일 */
        fun tell(c: Context, what: String, server: String? = null, topic: String? = null) =
            c.sendBroadcast(Intent(c, ActionReceiver::class.java).setAction(what).addFlags(Intent.FLAG_RECEIVER_FOREGROUND).putExtra("server", server).putExtra("topic", topic))
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) { if (i.action == Intent.ACTION_BOOT_COMPLETED || i.action == Intent.ACTION_MY_PACKAGE_REPLACED) PushService.start(c) }
}
