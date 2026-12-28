package app.withpic.alert

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import java.lang.ref.WeakReference

/** 잠금 화면 위에 뜨는 긴급 알람 화면. */
class AlarmActivity : Activity() {
    private var seq = ""

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 27) window.addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON)
        current = WeakReference(this)
        draw(intent)
    }

    override fun onNewIntent(i: Intent) { super.onNewIntent(i); setIntent(i); draw(i) }

    private fun draw(i: Intent) {
        seq = i.getStringExtra("tag") ?: return finish()
        val ack = i.getStringExtra("ack")
        val d = resources.displayMetrics.density
        fun dp(v: Int) = (v * d).toInt()
        fun text(s: String, size: Float, color: Int, bold: Boolean = false) = TextView(this).apply { text = s; textSize = size; setTextColor(color); if (bold) typeface = Typeface.DEFAULT_BOLD; setLineSpacing(0f, 1.15f) }
        fun button(s: String, bg: Int, fg: Int, f: () -> Unit) = Button(this).apply {
            text = s; textSize = 18f; setTextColor(fg); isAllCaps = false; stateListAnimator = null; typeface = Typeface.DEFAULT_BOLD
            background = GradientDrawable().apply { setColor(bg); cornerRadius = dp(16).toFloat() }
            layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, dp(64)).apply { topMargin = dp(12) }
            setOnClickListener { f() }
        }
        val red = 0xFFCF2A1E.toInt()
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; setBackgroundColor(red); setPadding(dp(24), dp(72), dp(24), dp(48))
            addView(text("긴급 알림", 18f, 0xFFFFD9D5.toInt(), true))
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER_VERTICAL
                addView(text(i.getStringExtra("title")?.removePrefix("긴급 · ") ?: "", 32f, Color.WHITE, true))
                addView(text(i.getStringExtra("body") ?: "", 18f, Color.WHITE).apply { maxLines = 8; setPadding(0, dp(12), 0, 0) })
            }, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
            if (ack != null) addView(button("확인", Color.WHITE, red) { sendBroadcast(Intent(context, ActionReceiver::class.java).setAction(ActionReceiver.ACK).putExtra("tag", seq).putExtra("ack", ack)); finish() }.apply { id = View.generateViewId(); contentDescription = "확인" })
            addView(button("열어 보기", 0xFFAD1F15.toInt(), Color.WHITE) { Alarm.stop(seq); startActivity(Intent(context, MainActivity::class.java).setAction("open.$seq").setData(i.getStringExtra("click")?.let { Uri.parse(it) }).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); finish() })
            addView(button("소리만 끄기", Color.TRANSPARENT, Color.WHITE) { Alarm.stop(seq); finish() }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        })
    }

    companion object {
        private var current: WeakReference<AlarmActivity>? = null
        /** 다른 사람이 확인했거나 해결된 알림이면 화면을 닫는다 */
        fun closed(tag: String) { current?.get()?.let { if (it.seq == tag && !it.isFinishing) it.finish() } }
        fun intent(c: Context, m: Msg): Intent = Intent(c, AlarmActivity::class.java).setAction("alarm.${m.tag}").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_USER_ACTION)
            .putExtra("tag", m.tag).putExtra("title", m.title).putExtra("body", m.body).putExtra("click", m.click).putExtra("ack", m.ack)
    }
}
