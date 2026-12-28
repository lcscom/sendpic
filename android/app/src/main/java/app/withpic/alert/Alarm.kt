package app.withpic.alert

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager

/** 긴급 알람 소리. 알람 음량을 쓰므로 무음·진동 모드에서도 들린다. 확인하거나 3분이 지나면 멈춘다. */
object Alarm {
    private const val LIMIT = 180_000L
    private val main = Handler(Looper.getMainLooper())
    private val tags = linkedSetOf<String>()
    private var player: MediaPlayer? = null
    private var restore: Int? = null
    private var wake: PowerManager.WakeLock? = null
    private var ctx: Context? = null
    val ringing get() = player != null
    /** 최근 소리 시작·정지 기록. 문제를 살펴볼 때 쓴다. */
    val trace = java.util.concurrent.ConcurrentLinkedDeque<String>()
    private fun note(s: String) { trace.add(s); while (trace.size > 20) trace.pollFirst(); android.util.Log.i("alertpic", "알람 $s") }
    private val timeout = Runnable { stopAll() }

    @Synchronized
    fun start(c: Context, tag: String) {
        note("start $tag")
        tags.add(tag)
        main.removeCallbacks(timeout)
        main.postDelayed(timeout, LIMIT)
        if (player != null) return
        val app = c.applicationContext
        ctx = app
        wake = app.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "alertpic:alarm").apply { acquire(LIMIT + 5000) }
        val audio = app.getSystemService(AudioManager::class.java)
        try {
            val now = audio.getStreamVolume(AudioManager.STREAM_ALARM)
            val floor = (audio.getStreamMaxVolume(AudioManager.STREAM_ALARM) * 0.7).toInt()
            if (now < floor) { audio.setStreamVolume(AudioManager.STREAM_ALARM, floor, 0); restore = now }
        } catch (e: SecurityException) { /* 완전 무음 모드에서는 음량을 바꿀 수 없다 */ }
        val attr = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build()
        player = try {
            MediaPlayer.create(app, R.raw.alarm, attr, audio.generateAudioSessionId())?.apply { isLooping = true; start() }
        } catch (e: Exception) { null }
        val wave = VibrationEffect.createWaveform(longArrayOf(0, 700, 300, 700, 900), 0)
        @Suppress("DEPRECATION") vibrator(app).vibrate(wave, attr)
    }

    /** 앱이 꺼졌다 켜졌을 때, 울리다 만 알람을 이어서 울린다 */
    fun resume(c: Context) {
        val s = Store(c)
        val m = s.ringing?.let { Msg.parse(it) } ?: return
        if (ringing) return
        if (System.currentTimeMillis() - m.time < LIMIT) PushService.deliver(c, m) else s.ringing = null
    }

    @Synchronized
    fun stop(tag: String) {
        note("stop $tag of $tags")
        if (tags.remove(tag) && tags.isEmpty()) stopAll()
    }

    @Synchronized
    fun stopAll() {
        note("stopAll $tags")
        tags.clear()
        main.removeCallbacks(timeout)
        player?.let { try { it.stop() } catch (e: IllegalStateException) { }; it.release() }
        player = null
        ctx?.let { c ->
            Store(c).ringing = null
            vibrator(c).cancel()
            restore?.let { try { c.getSystemService(AudioManager::class.java).setStreamVolume(AudioManager.STREAM_ALARM, it, 0) } catch (e: SecurityException) { } }
        }
        restore = null
        wake?.let { if (it.isHeld) it.release() }
        wake = null
    }

    @Suppress("DEPRECATION")
    private fun vibrator(c: Context): Vibrator =
        if (Build.VERSION.SDK_INT >= 31) c.getSystemService(VibratorManager::class.java).defaultVibrator else c.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
}
