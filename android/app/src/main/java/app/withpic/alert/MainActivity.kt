package app.withpic.alert

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.Settings
import android.text.InputType
import android.util.Base64
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.EditorInfo
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.browser.customtabs.CustomTabsIntent
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import org.json.JSONObject
import java.security.MessageDigest
import java.security.SecureRandom

/** 알림픽 화면. 서버의 웹 화면을 띄우고, 알림·로그인·파일은 폰 기능으로 처리한다. */
class MainActivity : Activity() {
    private lateinit var store: UiStore
    private var connected = false
    private val state = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) { connected = i.getBooleanExtra("connected", false); report() }
    }
    private lateinit var root: FrameLayout
    private var web: WebView? = null
    private var picker: ValueCallback<Array<Uri>>? = null
    private var pendingPath: String? = null
    private val debug get() = applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        store = UiStore(this)
        Notify.channels(this)
        root = FrameLayout(this)
        setContentView(root)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        paint(false)
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, i ->
            val a = i.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            v.setPadding(a.left, a.top, a.right, maxOf(a.bottom, i.getInsets(WindowInsetsCompat.Type.ime()).bottom))
            WindowInsetsCompat.CONSUMED
        }
        if (store.server == null) setup() else openWeb()
        handle(intent)
        ActionReceiver.tell(this, ActionReceiver.CHECK)
    }

    override fun onNewIntent(i: Intent) { super.onNewIntent(i); setIntent(i); handle(i) }
    override fun onResume() { super.onResume(); ContextCompat.registerReceiver(this, state, IntentFilter(PushService.STATE), ContextCompat.RECEIVER_NOT_EXPORTED); ActionReceiver.tell(this, ActionReceiver.ASK); web?.onResume(); report() }
    override fun onPause() { super.onPause(); unregisterReceiver(state); web?.onPause(); CookieManager.getInstance().flush() }
    override fun onDestroy() { web?.destroy(); web = null; super.onDestroy() }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val w = web
        if (w != null && w.canGoBack()) w.goBack() else moveTaskToBack(true)
    }

    /* ───────────── 서버 주소 ───────────── */

    private fun setup(preset: String = "") {
        paint(false)
        web?.destroy(); web = null
        val d = resources.displayMetrics.density
        fun dp(v: Int) = (v * d).toInt()
        val input = EditText(this).apply {
            hint = "alert.example.com"; setText(preset); inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI; imeOptions = EditorInfo.IME_ACTION_GO; textSize = 18f; contentDescription = "서버 주소"
        }
        val go = { val s = Store.clean(input.text.toString(), debug); if (s == null) toast("https 주소를 입력하세요. 예: alert.example.com") else { useServer(s); openWeb() } }
        input.setOnEditorActionListener { _, _, _ -> go(); true }
        root.removeAllViews()
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER_VERTICAL; setPadding(dp(24), 0, dp(24), 0)
            addView(TextView(context).apply { text = "알림픽"; textSize = 28f; typeface = Typeface.DEFAULT_BOLD; setTextColor(0xFF14171F.toInt()) })
            addView(TextView(context).apply { text = "회사나 팀에서 쓰는 알림픽 서버 주소를 입력하세요."; textSize = 16f; setTextColor(0xFF626A7A.toInt()); setPadding(0, dp(8), 0, dp(20)) })
            addView(input, LinearLayout.LayoutParams(MATCH_PARENT, dp(56)))
            addView(Button(context).apply {
                text = "연결"; isAllCaps = false; textSize = 17f; setTextColor(Color.WHITE); stateListAnimator = null
                background = android.graphics.drawable.GradientDrawable().apply { setColor(0xFF14171F.toInt()); cornerRadius = dp(14).toFloat() }
                setOnClickListener { go() }
            }, LinearLayout.LayoutParams(MATCH_PARENT, dp(52)).apply { topMargin = dp(16) })
        }, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
    }

    private fun useServer(s: String) {
        if (s != store.server) ActionReceiver.tell(this, ActionReceiver.UNLINK)
        store.server = s
    }

    /* ───────────── 웹 화면 ───────────── */

    @SuppressLint("SetJavaScriptEnabled")
    private fun openWeb(path: String = "/") {
        val base = store.server ?: return setup()
        val host = Uri.parse(base).host
        val w = web ?: WebView(this).also { w ->
            web = w
            root.removeAllViews()
            root.addView(w, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            w.settings.apply {
                javaScriptEnabled = true; domStorageEnabled = true; allowFileAccess = false; allowContentAccess = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW; mediaPlaybackRequiresUserGesture = false
                userAgentString = "$userAgentString AlertpicApp/android ${packageManager.getPackageInfo(packageName, 0).versionName}"
                if (Build.VERSION.SDK_INT >= 33) isAlgorithmicDarkeningAllowed = false
            }
            WebView.setWebContentsDebuggingEnabled(debug)
            CookieManager.getInstance().setAcceptThirdPartyCookies(w, false)
            w.addJavascriptInterface(Bridge(), "AlertpicNative")
            w.webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest): Boolean = r.isForMainFrame && route(r.url)
                override fun onPageFinished(v: WebView, url: String) { report(); pendingPath?.let { pendingPath = null; jump(it) } }
                override fun onReceivedError(v: WebView, r: WebResourceRequest, e: WebResourceError) { if (r.isForMainFrame) offline() }
            }
            w.webChromeClient = object : WebChromeClient() {
                // 음성 메시지: 우리 서버 화면이 마이크를 달라고 할 때만, 폰 권한을 확인하고 내준다
                override fun onPermissionRequest(r: PermissionRequest) = runOnUiThread {
                    val o = r.origin
                    val ours = "${o.scheme}://${o.host}${if (o.port > 0) ":${o.port}" else ""}" == store.server
                    if (!ours || r.resources.any { it != PermissionRequest.RESOURCE_AUDIO_CAPTURE }) r.deny()
                    else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) r.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                    else { mic?.deny(); mic = r; requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MIC) }
                }
                override fun onPermissionRequestCanceled(r: PermissionRequest) { if (mic === r) mic = null }
                override fun onShowFileChooser(v: WebView, cb: ValueCallback<Array<Uri>>, p: FileChooserParams): Boolean {
                    picker?.onReceiveValue(null); picker = cb
                    val i = Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                        .putExtra(Intent.EXTRA_MIME_TYPES, p.acceptTypes.filter { it.contains('/') }.toTypedArray().ifEmpty { arrayOf("*/*") })
                        .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, p.mode == FileChooserParams.MODE_OPEN_MULTIPLE)
                    return try { @Suppress("DEPRECATION") startActivityForResult(Intent.createChooser(i, "보낼 파일 고르기"), PICK); true } catch (e: ActivityNotFoundException) { picker = null; false }
                }
            }
            w.setDownloadListener { url, ua, cd, mime, _ -> download(url, ua, cd, mime, host) }
        }
        w.loadUrl(base + path)
    }

    /** true를 돌려주면 웹 화면은 이동하지 않는다. */
    private fun route(u: Uri): Boolean {
        val base = store.server ?: return true
        val ours = "${u.scheme}://${u.host}${if (u.port > 0) ":${u.port}" else ""}" == base
        if (ours) {
            // 구글이 앱 안의 웹 화면 로그인을 막으므로 기본 브라우저에서 로그인하고 돌아온다
            if (Regex("/auth/(google|kakao|oidc)").matches(u.path ?: "")) { login(u); return true }
            return false
        }
        if (u.scheme in listOf("javascript", "file", "content", "data", "intent")) return true
        try { startActivity(Intent(Intent.ACTION_VIEW, u).addCategory(Intent.CATEGORY_BROWSABLE)) } catch (e: ActivityNotFoundException) { toast("이 주소를 열 앱이 없습니다") }
        return true
    }

    private fun login(u: Uri) {
        val raw = ByteArray(32).also { SecureRandom().nextBytes(it) }
        val b64 = Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING
        val v = Base64.encodeToString(raw, b64)
        store.verifier = v
        val app = Base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(v.toByteArray()), b64)
        val url = u.buildUpon().appendQueryParameter("app", app).build()
        try { CustomTabsIntent.Builder().setShowTitle(true).build().launchUrl(this, url) } catch (e: ActivityNotFoundException) { toast("브라우저를 찾을 수 없습니다") }
    }

    private fun handle(i: Intent) {
        val u = i.data ?: return
        i.data = null
        val base = store.server
        when {
            u.scheme == "alertpic" && u.host == "login" -> {
                val v = store.verifier ?: return
                store.verifier = null
                openWeb("/auth/app?code=${Uri.encode(u.getQueryParameter("code") ?: "")}&v=$v")
            }
            u.scheme == "alertpic" && u.host == "open" -> {
                val path = (u.getQueryParameter("path") ?: "/").let { if (it.startsWith("/") && !it.startsWith("//")) it else "/" }
                val s = u.getQueryParameter("server")?.let { Store.clean(it, debug) }
                if (s == null || s == base) { if (base != null) openWeb(path) }
                else AlertDialog.Builder(this).setTitle("이 서버에 연결할까요?").setMessage(Uri.parse(s).host + if (base != null) "\n\n지금 연결된 서버에서는 로그아웃됩니다." else "")
                    .setPositiveButton("연결") { _, _ -> useServer(s); openWeb(path) }.setNegativeButton("취소", null).show()
            }
            base != null && u.toString().startsWith("$base/#") -> { val p = u.fragment ?: "/"; if (web?.progress == 100 && web?.url?.startsWith("$base/") == true) jump(p) else pendingPath = p }
        }
    }

    private fun jump(path: String) { web?.evaluateJavascript("window.alertpicGo ? alertpicGo(${JSONObject.quote(path)}) : (location.hash = ${JSONObject.quote(path)})", null) }

    private fun offline() {
        val base = store.server ?: return
        AlertDialog.Builder(this).setTitle("서버에 연결할 수 없습니다").setMessage(Uri.parse(base).host + "\n\n인터넷 연결을 확인하세요.").setCancelable(false)
            .setPositiveButton("다시 시도") { _, _ -> openWeb() }.setNegativeButton("서버 주소 바꾸기") { _, _ -> setup(Uri.parse(base).host ?: "") }.show()
    }

    /* ───────────── 웹 화면과 주고받기 ───────────── */

    private inner class Bridge {
        @JavascriptInterface
        fun post(s: String) = runOnUiThread {
            val base = store.server
            if (base == null || web?.url?.startsWith("$base/") != true) return@runOnUiThread
            val o = try { JSONObject(s) } catch (e: Exception) { return@runOnUiThread }
            when (o.optString("type")) {
                "start" -> {
                    val t = o.optString("topic")
                    if (!Regex("up[a-f0-9]{32}").matches(t)) return@runOnUiThread
                    ActionReceiver.tell(this@MainActivity, ActionReceiver.LINK, base, t); report()
                }
                "stop" -> ActionReceiver.tell(this@MainActivity, ActionReceiver.UNLINK)
                "permission" -> askNotify()
                "battery" -> @SuppressLint("BatteryLife") { safely(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))) }
                "fullscreen" -> if (Build.VERSION.SDK_INT >= 34) safely(Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, Uri.parse("package:$packageName")))
                "settings" -> safely(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
                "test" -> ActionReceiver.tell(this@MainActivity, ActionReceiver.TEST)
                "state" -> report()
                "theme" -> paint(o.optBoolean("dark"))
            }
        }
    }

    private fun report() {
        val s = Store.state(this)
        val o = JSONObject().put("push", if (s.getBoolean("push")) "granted" else "denied").put("connected", connected)
            .put("battery", s.getBoolean("battery")).put("fullscreen", s.getBoolean("full")).put("device", s.getString("device")).put("id", s.getString("id"))
        runOnUiThread { web?.evaluateJavascript("window.alertpicState && alertpicState($o)", null) }
    }

    private fun askNotify() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED && !asked) { asked = true; requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFY) }
        else safely(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
    }
    private var asked = false
    private var mic: PermissionRequest? = null

    override fun onRequestPermissionsResult(code: Int, p: Array<out String>, r: IntArray) {
        super.onRequestPermissionsResult(code, p, r)
        if (code == MIC) { val m = mic; mic = null; if (r.firstOrNull() == PackageManager.PERMISSION_GRANTED) m?.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) else m?.deny() }
        report()
    }

    /** 웹 화면의 밝기에 맞춰 상태 표시줄과 배경을 칠한다 */
    private fun paint(dark: Boolean) {
        root.setBackgroundColor(if (dark) 0xFF12151C.toInt() else Color.WHITE)
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 35) window.navigationBarColor = if (dark) 0xFF12151C.toInt() else Color.WHITE
        WindowCompat.getInsetsController(window, root).apply { isAppearanceLightStatusBars = !dark; isAppearanceLightNavigationBars = !dark }
    }

    private fun safely(i: Intent) { try { startActivity(i) } catch (e: ActivityNotFoundException) { toast("폰 설정에서 직접 바꿔 주세요") } }

    /* ───────────── 파일 ───────────── */

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(code: Int, result: Int, data: Intent?) {
        @Suppress("DEPRECATION") super.onActivityResult(code, result, data)
        if (code != PICK) return
        val out = mutableListOf<Uri>()
        if (result == RESULT_OK && data != null) { data.clipData?.let { for (n in 0 until it.itemCount) out.add(it.getItemAt(n).uri) }; if (out.isEmpty()) data.data?.let { out.add(it) } }
        picker?.onReceiveValue(if (out.isEmpty()) null else out.toTypedArray()); picker = null
    }

    private fun download(url: String, ua: String, cd: String?, mime: String?, host: String?) {
        val u = Uri.parse(url)
        if (u.host != host) { route(u); return }
        if (Build.VERSION.SDK_INT < 29 && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) { requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), 3); toast("저장을 허용한 뒤 다시 누르세요"); return }
        val name = URLUtil.guessFileName(url, cd, mime)
        getSystemService(DownloadManager::class.java).enqueue(DownloadManager.Request(u).addRequestHeader("Cookie", CookieManager.getInstance().getCookie(url) ?: "").addRequestHeader("User-Agent", ua)
            .setMimeType(mime).setTitle(name).setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED).setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "Alertpic/$name"))
        toast("다운로드 폴더에 저장합니다")
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    companion object { private const val PICK = 1; private const val NOTIFY = 2; private const val MIC = 4 }
}
