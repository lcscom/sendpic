package app.withpic.alert

import android.app.NotificationManager
import android.content.Intent
import android.media.AudioManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.Until
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList

/** 폰 안에 가짜 서버를 띄우고, 실제 연결·알림·알람 소리·확인까지 확인한다. */
@RunWith(AndroidJUnit4::class)
class AlarmTest {
    private val c = InstrumentationRegistry.getInstrumentation().targetContext
    private val ui = UiDevice.getInstance(InstrumentationRegistry.getInstrumentation())
    private val nm = c.getSystemService(NotificationManager::class.java)
    private val server = MockWebServer()
    private val paths = CopyOnWriteArrayList<String>()
    private val said = CopyOnWriteArrayList<String>()
    private val sockets = CopyOnWriteArrayList<WebSocket>()
    private val topic = "up" + "a".repeat(32)

    @Volatile private var hello: String? = null
    private fun until(what: String, ms: Long = 15000, f: () -> Boolean) { val t = System.currentTimeMillis(); while (!f()) { if (System.currentTimeMillis() - t > ms) throw AssertionError("시간 초과: $what / $paths / 소리 ${Alarm.trace}"); Thread.sleep(50) } }
    private fun msg(id: String, tag: String, pri: Int, title: String, event: String = "message") = sockets.last().send("""{"id":"$id","time":${System.currentTimeMillis() / 1000},"event":"$event","topic":"$topic","sequence_id":"$tag","title":"$title","message":"esx10.rangers.lab 응답 없음","priority":$pri,"click":"${base()}/#/a/1","actions":[{"id":"1","action":"http","label":"확인","url":"${base()}/$topic/ack/${tag.drop(1)}","method":"POST"}]}""")
    private fun base() = "http://localhost:${server.port}"
    private fun shot(name: String) { ui.takeScreenshot(File(c.getExternalFilesDir(null), "$name.png")) }

    @Before fun up() {
        listOf("android.permission.POST_NOTIFICATIONS", "android.permission.RECORD_AUDIO").forEach { ui.executeShellCommand("pm grant ${c.packageName} $it") }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(r: RecordedRequest): MockResponse {
                paths.add("${r.method} ${r.path}"); r.getHeader("X-Alertpic")?.let { hello = it }
                return when {
                    r.path!!.contains("/ws") -> MockResponse().withWebSocketUpgrade(object : WebSocketListener() { override fun onOpen(s: WebSocket, x: Response) { sockets.add(s); s.send("""{"id":"o","time":1,"event":"open","topic":"$topic"}""") }; override fun onMessage(s: WebSocket, text: String) { said.add(text) } })
                    r.path!!.contains("/ack/") -> MockResponse().setBody("{}")
                    else -> MockResponse().setHeader("content-type", "text/html").setBody("<title>x</title><h1>서버 화면</h1><script>window.alertpicState=s=>document.body.append(JSON.stringify(s));AlertpicNative.post(JSON.stringify({type:'theme',dark:true}));navigator.mediaDevices.getUserMedia({audio:true}).then(m=>{m.getTracks().forEach(t=>t.stop());fetch('/mic-ok')},e=>fetch('/mic-'+e.name));AlertpicNative.post(JSON.stringify({type:'start',topic:'$topic'}))</script>")
                }
            }
        }
        server.start()
        c.getSharedPreferences("alertpic", 0).edit().clear().commit()
        Store(c).apply { this.server = null; topic = null; lastId = null; ringing = null }
    }

    @After fun down() { Alarm.stopAll(); c.stopService(Intent(c, PushService::class.java)); nm.cancelAll(); server.shutdown() }

    @Test fun wholeFlow() {
        val audio = c.getSystemService(AudioManager::class.java)
        audio.setStreamVolume(AudioManager.STREAM_ALARM, 1, 0)
        c.startActivity(Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        assertNotNull(ui.wait(Until.findObject(By.desc("서버 주소")), 15000)); shot("1-server")
        ui.findObject(By.desc("서버 주소")).text = base()
        ui.findObject(By.text("연결")).click()
        until("웹 화면이 주제를 넘겨 연결") { sockets.isNotEmpty() && PushService.connected }
        assertTrue(paths.any { it == "GET /$topic/ws?since=none" })
        val me = org.json.JSONObject(hello!!); assertEquals(Store.phoneId(c), me.getString("id")); assertTrue(me.getBoolean("push")); assertTrue(hello!!.all { it in ' '..'~' })

        until("웹 화면의 마이크 사용") { paths.any { it == "GET /mic-ok" } }

        // 주의: 소리 알림만 뜨고 알람은 울리지 않는다
        msg("m1", "a1", 4, "주의 · Datastore 사용량"); until("주의 알림") { nm.activeNotifications.any { it.id == "a1".hashCode() } }; until("도착 보고") { "got a1" in said }
        assertEquals(Notify.WARN, nm.activeNotifications.first { it.id == "a1".hashCode() }.notification.channelId); assertFalse(Alarm.ringing)

        // 잠긴 화면에서 긴급: 알람이 울리고 화면이 켜진다
        ui.sleep(); Thread.sleep(1500)
        msg("m2", "a2", 5, "긴급 · Host connection lost"); until("알람 소리") { Alarm.ringing }
        assertTrue(audio.getStreamVolume(AudioManager.STREAM_ALARM) >= (audio.getStreamMaxVolume(AudioManager.STREAM_ALARM) * 0.7).toInt())
        // 울리는 도중 구글 플레이 서비스가 재시작해도 알람은 계속 울린다. 전에는 이때 앱 전체가 꺼졌다.
        ui.executeShellCommand("am force-stop com.google.android.gms"); Thread.sleep(2000); assertTrue("플레이 서비스 재시작 뒤에도 울림", Alarm.ringing)
        assertNotNull("알람 화면", ui.wait(Until.findObject(By.text("Host connection lost")), 15000)); shot("2-alarm")
        ui.findObject(By.pkg(c.packageName).desc("확인")).click()
        until("확인 전송") { paths.contains("POST /$topic/ack/2") }; assertFalse("다른 알림을 확인함", paths.contains("POST /$topic/ack/1")); until("알람 멈춤") { !Alarm.ringing }; until("알림 정리") { nm.activeNotifications.none { it.id == "a2".hashCode() } }
        assertEquals(1, audio.getStreamVolume(AudioManager.STREAM_ALARM))

        // 다른 사람이 확인하면 소리와 알림이 함께 사라진다
        msg("m3", "a3", 5, "긴급 · 두 번째"); until("두 번째 알람") { Alarm.ringing }
        msg("m4", "a3", 1, "", "message_clear"); until("긴급 도착 보고") { "got a2" in said && "got a3" in said }; until("함께 멈춤") { !Alarm.ringing && nm.activeNotifications.none { it.id == "a3".hashCode() } }

        // 연결이 끊기면 마지막 알림부터 이어서 받는다
        sockets.last().close(1000, null); until("다시 연결") { paths.contains("GET /$topic/ws?since=m4") }

        // 울리다가 앱이 꺼졌으면 다시 켜질 때 이어서 울리고, 오래된 것은 울리지 않는다
        until("연결됨") { PushService.connected }; c.stopService(Intent(c, PushService::class.java)); until("서비스 종료") { !PushService.connected }
        Store(c).ringing = Msg("m9", "message", "a9", "긴급 · 이어서 울림", "", 5, null, null, System.currentTimeMillis()).json()
        PushService.start(c); until("이어서 울림") { Alarm.ringing }; Alarm.stop("a9"); assertNull(Store(c).ringing)
    }

    @Test fun serverAddress() {
        assertEquals("https://a.example.com", Store.clean(" a.example.com/ ")); assertEquals("https://a.example.com:8443", Store.clean("https://A.example.com:8443/x"))
        for (bad in listOf("", "http://a.example.com", "http://localhost", "javascript://a", "https://u:p@a.example.com", "a b")) assertNull(bad, Store.clean(bad))
    }
}
