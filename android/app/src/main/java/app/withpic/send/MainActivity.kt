package app.withpic.send

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ContentValues
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.util.Base64
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.OutputStream

class MainActivity : Activity() {

    private lateinit var root: FrameLayout
    private lateinit var web: WebView

    private val baseUrl: String get() = BuildConfig.BASE_URL
    private val baseHost: String get() = Uri.parse(BuildConfig.BASE_URL).host?.lowercase() ?: "s.withpic.app"

    // 파일 선택 (<input type="file">)
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingMultiple = false
    private var cameraOutputUri: Uri? = null
    private var cameraTempFile: File? = null

    // WebView 카메라 권한 요청 대기
    private var pendingWebPermission: PermissionRequest? = null

    // HTTP 다운로드가 저장 권한을 기다리는 동안 (Android 9 이하)
    private var pendingDownload: PendingDownload? = null

    // 공유 인텐트 → 웹으로 전달
    private data class SharedItem(val uri: Uri, val name: String, val mime: String)
    private var sharedItems: List<SharedItem> = emptyList()
    private var sharedText: String? = null
    private var sharePending = false

    // blob:/data: 다운로드 스트림 (JS 브리지 스레드에서 사용)
    private val dlLock = Any()
    private var dlOut: OutputStream? = null
    private var dlMediaUri: Uri? = null
    private var dlFile: File? = null
    private var dlFailed = false
    private var dlName = "sendpic-download"

    private sealed class PendingDownload {
        data class Http(val url: String, val userAgent: String, val contentDisposition: String, val mime: String) : PendingDownload()
        data class Blob(val url: String, val mime: String) : PendingDownload()
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val bg = ContextCompat.getColor(this, R.color.bg)

        // Android 16(API 36): setContentView 를 먼저 호출한 뒤에 시스템 바를 설정해야 크래시가 없다.
        root = FrameLayout(this).apply { setBackgroundColor(bg) }
        web = WebView(this)
        root.addView(web, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)
        setupSystemBars()

        setupWebView()

        val restored = savedInstanceState != null && web.restoreState(savedInstanceState) != null
        if (!restored) {
            handleIntent(intent, initial = true)
        } else if (sharePending) {
            web.post { maybeInjectShare() }
        }
    }

    // ------------------------------------------------------------------ 시스템 바 / 안전 영역
    private fun isNight(): Boolean =
        (resources.configuration.uiMode and android.content.res.Configuration.UI_MODE_NIGHT_MASK) ==
                android.content.res.Configuration.UI_MODE_NIGHT_YES

    private fun setupSystemBars() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val controller = WindowInsetsControllerCompat(window, window.decorView)
        controller.isAppearanceLightStatusBars = !isNight()
        controller.isAppearanceLightNavigationBars = !isNight()

        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 35) {
            window.statusBarColor = Color.TRANSPARENT
            window.navigationBarColor = if (Build.VERSION.SDK_INT < 29) {
                ContextCompat.getColor(this, R.color.bg)
            } else {
                Color.TRANSPARENT
            }
            if (Build.VERSION.SDK_INT >= 28) {
                window.navigationBarDividerColor = Color.TRANSPARENT
            }
        }
        if (Build.VERSION.SDK_INT >= 28) {
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode = if (Build.VERSION.SDK_INT >= 30) {
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
                } else {
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                }
            }
        }

        // 상태바·내비게이션바·키보드 만큼 내용을 안쪽으로 → 웹의 safe-area 와 겹치지 않는다.
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            v.setPadding(bars.left, bars.top, bars.right, maxOf(bars.bottom, ime.bottom))
            insets
        }
        root.requestApplyInsets()
    }

    // ------------------------------------------------------------------ WebView
    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        web.setBackgroundColor(ContextCompat.getColor(this, R.color.bg))
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            loadWithOverviewMode = true
            useWideViewPort = true
            setSupportZoom(false)
            builtInZoomControls = false
            displayZoomControls = false
            mediaPlaybackRequiresUserGesture = true
            allowFileAccess = false
            allowContentAccess = false
            allowFileAccessFromFileURLs = false
            allowUniversalAccessFromFileURLs = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setGeolocationEnabled(false)
            javaScriptCanOpenWindowsAutomatically = true
            userAgentString = "$userAgentString SendPicAndroid/${BuildConfig.VERSION_NAME}"
            if (Build.VERSION.SDK_INT >= 33) isAlgorithmicDarkeningAllowed = false
        }
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(web, false)
        }
        web.addJavascriptInterface(DownloadBridge(), "SendPicAndroid")

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                route(request.url)

            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                val uri = request.url
                if (uri.host?.lowercase() == baseHost && uri.path == "/__native_share") {
                    return serveShared(uri)
                }
                return super.shouldInterceptRequest(view, request)
            }

            override fun onPageFinished(view: WebView, url: String) {
                CookieManager.getInstance().flush()
                injectHooks()
                if (sharePending && url.startsWith(baseUrl)) maybeInjectShare()
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) showOffline()
            }

            override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, errorResponse: WebResourceResponse) {
                if (request.isForMainFrame && (errorResponse.statusCode in 500..599)) showOffline()
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams
            ): Boolean {
                filePathCallback?.onReceiveValue(null)
                filePathCallback = callback
                pendingMultiple = params.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                val accepts = params.acceptTypes?.filter { it.isNotBlank() } ?: emptyList()
                val canCapture = accepts.isEmpty() || accepts.any { it == "*/*" || it.startsWith("image/") }
                if (canCapture && params.isCaptureEnabled) {
                    requestCameraThenCapture()      // 웹의 '사진 찍어 보내기': 묻지 않고 바로 카메라
                } else if (canCapture) {
                    AlertDialog.Builder(this@MainActivity)
                        .setTitle(R.string.attach_title)
                        .setItems(arrayOf(getString(R.string.attach_files), getString(R.string.attach_camera), getString(R.string.cancel))) { _, which ->
                            when (which) {
                                0 -> launchFilePicker()
                                1 -> requestCameraThenCapture()
                                else -> cancelFileChooser()
                            }
                        }
                        .setOnCancelListener { cancelFileChooser() }
                        .show()
                } else {
                    launchFilePicker()
                }
                return true
            }

            override fun onPermissionRequest(request: PermissionRequest) {
                val host = request.origin?.host?.lowercase() ?: ""
                if (host != baseHost) {
                    request.deny()
                    return
                }
                val res = request.resources
                val wantVideo = res.contains(PermissionRequest.RESOURCE_VIDEO_CAPTURE)
                // 마이크(RECORD_AUDIO)는 쓰지 않는 앱이라 선언·요청하지 않는다.
                val wantAudio = res.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
                if (!wantVideo || wantAudio) {
                    request.deny()
                    return
                }
                if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                    request.grant(arrayOf(PermissionRequest.RESOURCE_VIDEO_CAPTURE))
                } else {
                    pendingWebPermission = request
                    requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA_WEB)
                }
            }
        }

        web.setDownloadListener { url, userAgent, contentDisposition, mimetype, _ ->
            handleDownload(url, userAgent, contentDisposition, mimetype)
        }
    }

    // ------------------------------------------------------------------ 인텐트 (공유·링크)
    private fun loadHome() {
        web.loadUrl(baseUrl)
    }

    private fun handleIntent(intent: Intent?, initial: Boolean) {
        if (intent == null) {
            if (initial) loadHome()
            return
        }
        when (intent.action) {
            Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE -> {
                val items = ArrayList<SharedItem>()
                val type = intent.type ?: ""
                if (type.startsWith("text/")) {
                    val t = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()?.trim()
                    if (!t.isNullOrEmpty()) sharedText = t
                }
                if (intent.action == Intent.ACTION_SEND_MULTIPLE) {
                    collectStreamUris(intent).forEach { addShared(it, items) }
                } else {
                    singleStream(intent)?.let { addShared(it, items) }
                }
                setIntent(Intent(Intent.ACTION_MAIN))
                if (items.isNotEmpty() || !sharedText.isNullOrEmpty()) {
                    sharedItems = items
                    sharePending = true
                    if (initial || web.url == null) loadHome()
                    else if (web.url?.startsWith(baseUrl) == true) maybeInjectShare()
                    else loadHome()
                } else {
                    if (initial) loadHome()
                }
            }

            Intent.ACTION_VIEW -> {
                val data = intent.data
                setIntent(Intent(Intent.ACTION_MAIN))
                if (data != null && (data.scheme == "http" || data.scheme == "https") && data.host?.lowercase() == baseHost) {
                    web.loadUrl(data.toString())
                } else {
                    loadHome()
                }
            }

            else -> if (initial) loadHome()
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIntent(intent, initial = false)
    }

    @Suppress("DEPRECATION")
    private fun singleStream(intent: Intent): Uri? {
        val uri = intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
        if (uri != null) return uri
        val clip = intent.clipData
        if (clip != null && clip.itemCount > 0) return clip.getItemAt(0).uri
        return intent.data
    }

    @Suppress("DEPRECATION")
    private fun collectStreamUris(intent: Intent): List<Uri> {
        val out = ArrayList<Uri>()
        val list = intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
        if (list != null) list.filterNotNull().forEach { out.add(it) }
        if (out.isEmpty()) {
            val clip = intent.clipData
            if (clip != null) for (i in 0 until clip.itemCount) clip.getItemAt(i).uri?.let { out.add(it) }
        }
        if (out.isEmpty()) intent.data?.let { out.add(it) }
        return out
    }

    private fun addShared(uri: Uri, out: MutableList<SharedItem>) {
        val name = queryString(uri, OpenableColumns.DISPLAY_NAME)
            ?: uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
            ?: "shared-file"
        val mime = contentResolver.getType(uri) ?: "application/octet-stream"
        out.add(SharedItem(uri, name, mime))
    }

    private fun queryString(uri: Uri, column: String): String? {
        return try {
            contentResolver.query(uri, arrayOf(column), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val i = c.getColumnIndex(column)
                    if (i >= 0) c.getString(i) else null
                } else null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun serveShared(uri: Uri): WebResourceResponse {
        val idx = uri.getQueryParameter("i")?.toIntOrNull() ?: -1
        val item = sharedItems.getOrNull(idx)
        val stream: InputStream? = try {
            item?.let { contentResolver.openInputStream(it.uri) }
        } catch (_: Exception) {
            null
        }
        if (item == null || stream == null) {
            return WebResourceResponse("text/plain", "utf-8", 404, "Not Found", emptyMap(), ByteArrayInputStream(ByteArray(0)))
        }
        return WebResourceResponse(
            item.mime,
            null,
            200,
            "OK",
            mapOf("Cache-Control" to "no-store"),
            stream
        )
    }

    /** 공유로 받은 파일·텍스트를 웹의 share_target 저장소(sendpic-share IndexedDB)에 넣고 /?share=1 로 이동 */
    private fun maybeInjectShare() {
        if (!sharePending) return
        sharePending = false
        val names = sharedItems.joinToString(",") { JSONObject.quote(it.name) }
        val types = sharedItems.joinToString(",") { JSONObject.quote(it.mime) }
        val fetches = sharedItems.indices.joinToString(",") { i ->
            "fetch('/__native_share?i=$i',{cache:'no-store'}).then(function(r){if(!r.ok)throw new Error('http '+r.status);return r.blob();}).then(function(b){return new File([b],[$names][$i],{type:[$types][$i]});})"
        }
        val fetchArr = if (sharedItems.isEmpty()) "Promise.resolve([])" else "Promise.all([$fetches])"
        val textQ = JSONObject.quote(sharedText ?: "")
        val js = """
            (function(){
              if (window.__spNativeShare) return;
              window.__spNativeShare = true;
              $fetchArr.then(function(files){
                return new Promise(function(resolve,reject){
                  var rq = indexedDB.open('sendpic-share', 1);
                  rq.onupgradeneeded = function(){ if(!rq.result.objectStoreNames.contains('items')) rq.result.createObjectStore('items'); };
                  rq.onerror = function(){ reject(rq.error); };
                  rq.onsuccess = function(){
                    var db = rq.result, tx = db.transaction('items','readwrite');
                    tx.objectStore('items').put({files: files, text: $textQ, at: Date.now()}, 'last');
                    tx.oncomplete = function(){ resolve(); };
                    tx.onerror = function(){ reject(tx.error); };
                  };
                });
              }).then(function(){ location.replace('/?share=1'); })
                .catch(function(){ location.replace('/?e=share'); });
            })();
        """.trimIndent()
        web.evaluateJavascript(js, null)
        sharedText = null
    }

    // ------------------------------------------------------------------ URL 라우팅 / OAuth
    private fun route(uri: Uri): Boolean {
        val scheme = uri.scheme?.lowercase() ?: return true
        when (scheme) {
            "http", "https" -> {
                val host = uri.host?.lowercase() ?: ""
                if (host == baseHost) {
                    // PDF 미리보기(/p/…)는 브라우저에서 (WebView 는 PDF 를 못 그린다)
                    if (uri.path?.startsWith("/p/") == true) {
                        openExternal(uri)
                        return true
                    }
                    return false
                }
                if (host == "kakao.com" || host.endsWith(".kakao.com") || host.endsWith(".kakaocdn.net")) {
                    // 카카오 로그인 흐름은 WebView 안에서 쿠키를 유지한 채 진행
                    return false
                }
                openExternal(uri)
                return true
            }

            "intent" -> {
                handleIntentUri(uri)
                return true
            }

            "kakaotalk", "kakaokompassauth", "kakaoplus", "kakaolink" -> {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                } catch (_: ActivityNotFoundException) {
                    toast(getString(R.string.kakao_not_installed))
                }
                return true
            }

            "mailto", "tel", "sms" -> {
                openExternal(uri)
                return true
            }

            else -> {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                } catch (_: ActivityNotFoundException) {
                    toast(getString(R.string.no_app))
                }
                return true
            }
        }
    }

    private fun handleIntentUri(uri: Uri) {
        try {
            val parsed = Intent.parseUri(uri.toString(), Intent.URI_INTENT_SCHEME)
            parsed.addCategory(Intent.CATEGORY_BROWSABLE)
            parsed.component = null
            startActivity(parsed)
        } catch (_: Exception) {
            val fallback = try {
                Intent.parseUri(uri.toString(), Intent.URI_INTENT_SCHEME).getStringExtra("browser_fallback_url")
            } catch (_: Exception) {
                null
            }
            if (!fallback.isNullOrEmpty()) openExternal(Uri.parse(fallback)) else toast(getString(R.string.no_app))
        }
    }

    private fun openExternal(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: Exception) {
            toast(getString(R.string.no_app))
        }
    }

    // ------------------------------------------------------------------ 파일 선택 / 카메라
    private fun cancelFileChooser() {
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
    }

    private fun launchFilePicker() {
        val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            if (pendingMultiple) putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }
        try {
            startActivityForResult(Intent.createChooser(intent, getString(R.string.attach_files)), REQ_FILE)
        } catch (_: Exception) {
            toast(getString(R.string.no_app))
            cancelFileChooser()
        }
    }

    private fun requestCameraThenCapture() {
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            launchCameraCapture()
        } else {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA_CAPTURE)
        }
    }

    private fun launchCameraCapture() {
        try {
            val dir = File(cacheDir, "shared").apply { mkdirs() }
            val file = File(dir, "IMG_${System.currentTimeMillis()}.jpg")
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
            cameraOutputUri = uri
            cameraTempFile = file
            val intent = Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
                putExtra(MediaStore.EXTRA_OUTPUT, uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                clipData = ClipData.newRawUri("output", uri)
            }
            startActivityForResult(intent, REQ_CAMERA)
        } catch (_: Exception) {
            cameraOutputUri = null
            toast(getString(R.string.no_camera_app))
            cancelFileChooser()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        when (requestCode) {
            REQ_FILE -> {
                val cb = filePathCallback
                filePathCallback = null
                if (resultCode != RESULT_OK || data == null) {
                    cb?.onReceiveValue(null)
                    return
                }
                val uris = ArrayList<Uri>()
                val clip = data.clipData
                if (clip != null && clip.itemCount > 0) {
                    for (i in 0 until clip.itemCount) clip.getItemAt(i).uri?.let { uris.add(it) }
                } else {
                    data.data?.let { uris.add(it) }
                }
                cb?.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
            }

            REQ_CAMERA -> {
                val cb = filePathCallback
                filePathCallback = null
                val uri = cameraOutputUri
                cameraOutputUri = null
                val temp = cameraTempFile
                cameraTempFile = null
                if (resultCode == RESULT_OK && uri != null) {
                    cb?.onReceiveValue(arrayOf(uri))
                } else {
                    cb?.onReceiveValue(null)
                    try { if (temp != null && temp.exists()) temp.delete() } catch (_: Exception) {}
                }
            }
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        when (requestCode) {
            REQ_CAMERA_CAPTURE -> {
                if (granted) launchCameraCapture()
                else {
                    toast(getString(R.string.camera_permission_needed))
                    cancelFileChooser()
                }
            }

            REQ_CAMERA_WEB -> {
                val req = pendingWebPermission
                pendingWebPermission = null
                if (req != null) {
                    if (granted) req.grant(arrayOf(PermissionRequest.RESOURCE_VIDEO_CAPTURE))
                    else req.deny()
                }
            }

            REQ_STORAGE -> {
                val job = pendingDownload
                pendingDownload = null
                if (granted && job != null) runPendingDownload(job)
                else toast(getString(R.string.storage_permission_needed))
            }
        }
    }

    // ------------------------------------------------------------------ 다운로드
    private fun handleDownload(url: String, userAgent: String, contentDisposition: String, mime: String) {
        val job = if (url.startsWith("blob:") || url.startsWith("data:")) {
            PendingDownload.Blob(url, mime)
        } else {
            PendingDownload.Http(url, userAgent, contentDisposition, mime)
        }
        if (Build.VERSION.SDK_INT < 29 &&
            checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED
        ) {
            pendingDownload = job
            requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_STORAGE)
            return
        }
        runPendingDownload(job)
    }

    private fun runPendingDownload(job: PendingDownload) {
        when (job) {
            is PendingDownload.Http -> startHttpDownload(job.url, job.userAgent, job.contentDisposition, job.mime)
            is PendingDownload.Blob -> startBlobDownload(job.url, job.mime)
        }
    }

    private fun startHttpDownload(url: String, userAgent: String, contentDisposition: String, mime: String) {
        try {
            val guess = URLUtil.guessFileName(url, contentDisposition, mime)
            val safe = sanitizeName(guess)
            val request = DownloadManager.Request(Uri.parse(url)).apply {
                if (mime.isNotBlank()) setMimeType(mime)
                CookieManager.getInstance().getCookie(url)?.let { addRequestHeader("Cookie", it) }
                if (userAgent.isNotBlank()) addRequestHeader("User-Agent", userAgent)
                addRequestHeader("Referer", "$baseUrl/")
                setTitle(safe)
                setDescription(getString(R.string.app_name))
                setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "SendPic/$safe")
                setAllowedOverMetered(true)
                setAllowedOverRoaming(false)
            }
            val dm = getSystemService(DownloadManager::class.java)
            dm.enqueue(request)
            toast(getString(R.string.download_started))
        } catch (_: Exception) {
            toast(getString(R.string.download_failed))
        }
    }

    private fun startBlobDownload(url: String, mime: String) {
        val urlQ = JSONObject.quote(url)
        val mimeQ = JSONObject.quote(mime.ifBlank { "application/octet-stream" })
        val js = """
            (function(){
              fetch($urlQ).then(function(r){ return r.blob(); }).then(function(blob){
                var CH = 384 * 1024;
                window.SendPicAndroid.startDownload('sendpic-download', blob.type || $mimeQ);
                function next(off){
                  if (off >= blob.size) { window.SendPicAndroid.finishDownload(); return; }
                  var r = new FileReader();
                  r.onload = function(){ var s = String(r.result); var i = s.indexOf(','); window.SendPicAndroid.writeChunk(s.slice(i+1)); next(off + CH); };
                  r.onerror = function(){ window.SendPicAndroid.failDownload(); };
                  r.readAsDataURL(blob.slice(off, Math.min(off + CH, blob.size)));
                }
                next(0);
              }).catch(function(){ window.SendPicAndroid.failDownload(); });
            })();
        """.trimIndent()
        web.evaluateJavascript(js, null)
    }

    /** 웹 페이지의 blob:/data: 다운로드(저장 링크)를 파일 이름과 함께 잡아 네이티브로 넘긴다 */
    private fun injectHooks() {
        val js = """
            (function(){
              if (window.__spNativeHooks) return;
              window.__spNativeHooks = true;
              function start(blob, name){
                var CH = 384 * 1024;
                window.SendPicAndroid.startDownload(name || 'sendpic-download', blob.type || 'application/octet-stream');
                function next(off){
                  if (off >= blob.size) { window.SendPicAndroid.finishDownload(); return; }
                  var r = new FileReader();
                  r.onload = function(){ var s = String(r.result); var i = s.indexOf(','); window.SendPicAndroid.writeChunk(s.slice(i+1)); next(off + CH); };
                  r.onerror = function(){ window.SendPicAndroid.failDownload(); };
                  r.readAsDataURL(blob.slice(off, Math.min(off + CH, blob.size)));
                }
                next(0);
              }
              function grab(a){
                if (!a) return false;
                var href = a.getAttribute('href') || '';
                if (href.indexOf('blob:') !== 0 && href.indexOf('data:') !== 0) return false;
                var name = a.getAttribute('download') || 'sendpic-download';
                fetch(href).then(function(r){ return r.blob(); }).then(function(b){ start(b, name); }).catch(function(){});
                return true;
              }
              var orig = HTMLAnchorElement.prototype.click;
              HTMLAnchorElement.prototype.click = function(){ if (grab(this)) return; return orig.apply(this, arguments); };
              document.addEventListener('click', function(e){
                var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
                if (a && grab(a)) { e.preventDefault(); e.stopPropagation(); }
              }, true);
            })();
        """.trimIndent()
        web.evaluateJavascript(js, null)
    }

    private fun sanitizeName(raw: String): String {
        val base = raw.substringAfterLast('/').substringAfterLast('\\')
            .replace(Regex("[\\x00-\\x1f<>:\"|?*]"), "_")
            .trim().trim('.')
        val safe = base.ifBlank { "sendpic-download" }
        if (safe.length <= 120) return safe
        val dot = safe.lastIndexOf('.')
        return if (dot in 1..100) safe.take(100) + safe.substring(dot) else safe.take(120)
    }

    inner class DownloadBridge {
        @JavascriptInterface
        fun startDownload(name: String, mime: String) {
            synchronized(dlLock) {
                closeDownloadLocked(delete = true)
                dlFailed = false
                dlName = sanitizeName(name)
                val mimeType = mime.ifBlank { "application/octet-stream" }
                try {
                    if (Build.VERSION.SDK_INT >= 29) {
                        val values = ContentValues().apply {
                            put(MediaStore.Downloads.DISPLAY_NAME, dlName)
                            put(MediaStore.Downloads.MIME_TYPE, mimeType)
                            put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/SendPic")
                            put(MediaStore.Downloads.IS_PENDING, 1)
                        }
                        val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                        dlMediaUri = uri
                        dlOut = uri?.let { contentResolver.openOutputStream(it) }
                    } else {
                        val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "SendPic")
                        if (!dir.exists()) dir.mkdirs()
                        val f = File(dir, dlName)
                        dlFile = f
                        dlOut = FileOutputStream(f)
                    }
                    if (dlOut == null) dlFailed = true
                } catch (_: Exception) {
                    dlFailed = true
                    closeDownloadLocked(delete = true)
                }
            }
        }

        @JavascriptInterface
        fun writeChunk(base64: String) {
            synchronized(dlLock) {
                val out = dlOut ?: return
                try {
                    out.write(Base64.decode(base64, Base64.DEFAULT))
                } catch (_: Exception) {
                    dlFailed = true
                }
            }
        }

        @JavascriptInterface
        fun finishDownload() {
            val ok: Boolean
            synchronized(dlLock) {
                ok = !dlFailed && dlOut != null
                closeDownloadLocked(delete = !ok)
            }
            runOnUiThread { toast(getString(if (ok) R.string.download_saved else R.string.download_failed)) }
        }

        @JavascriptInterface
        fun failDownload() {
            synchronized(dlLock) { closeDownloadLocked(delete = true) }
            runOnUiThread { toast(getString(R.string.download_failed)) }
        }
    }

    private fun closeDownloadLocked(delete: Boolean) {
        val out = dlOut
        dlOut = null
        try {
            out?.close()
        } catch (_: Exception) {
        }
        val mediaUri = dlMediaUri
        dlMediaUri = null
        val file = dlFile
        dlFile = null
        try {
            if (mediaUri != null) {
                if (delete) {
                    contentResolver.delete(mediaUri, null, null)
                } else if (Build.VERSION.SDK_INT >= 29) {
                    val values = ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }
                    contentResolver.update(mediaUri, values, null, null)
                }
            } else if (file != null) {
                if (delete && file.exists()) file.delete()
            }
        } catch (_: Exception) {
        }
    }

    // ------------------------------------------------------------------ 오프라인 화면 / 생명주기
    private fun showOffline() {
        val night = isNight()
        val bg = if (night) "#0B1024" else "#EEF1FA"
        val ink = if (night) "#EEF0FF" else "#121633"
        val sub = if (night) "#B3B9DA" else "#8A90AD"
        val html = """
            <!doctype html><html lang="ko"><head><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
            <style>
              html,body{height:100%;margin:0}
              body{display:flex;align-items:center;justify-content:center;text-align:center;background:$bg;color:$ink;
                font-family:-apple-system,BlinkMacSystemFont,"Pretendard","Noto Sans KR",sans-serif}
              .box{padding:24px;max-width:340px}
              .ico{font-size:46px;line-height:1}
              h1{font-size:20px;margin:14px 0 6px;letter-spacing:-.02em}
              p{color:$sub;font-size:14px;margin:0 0 20px}
              a{display:inline-block;padding:13px 26px;border-radius:14px;background:#4558F0;color:#fff;
                text-decoration:none;font-weight:700;font-size:15px}
            </style></head>
            <body><div class="box"><div class="ico">📡</div>
            <h1>${escapeHtml(getString(R.string.offline_title))}</h1>
            <p>${escapeHtml(getString(R.string.offline_body))}</p>
            <a href="$baseUrl">${escapeHtml(getString(R.string.retry))}</a>
            </div></body></html>
        """.trimIndent()
        web.loadDataWithBaseURL(baseUrl, html, "text/html", "utf-8", baseUrl)
    }

    private fun escapeHtml(s: String): String =
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;")

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (::web.isInitialized && web.canGoBack()) web.goBack()
        else @Suppress("DEPRECATION") super.onBackPressed()
    }

    override fun onDestroy() {
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        pendingWebPermission?.deny()
        pendingWebPermission = null
        synchronized(dlLock) { closeDownloadLocked(delete = true) }
        if (::web.isInitialized) {
            try { web.removeJavascriptInterface("SendPicAndroid") } catch (_: Exception) {}
            try { web.stopLoading() } catch (_: Exception) {}
            try { (web.parent as? ViewGroup)?.removeView(web) } catch (_: Exception) {}
            try { web.destroy() } catch (_: Exception) {}
        }
        super.onDestroy()
    }

    companion object {
        private const val REQ_FILE = 101
        private const val REQ_CAMERA = 102
        private const val REQ_CAMERA_CAPTURE = 103
        private const val REQ_CAMERA_WEB = 104
        private const val REQ_STORAGE = 105
    }
}
