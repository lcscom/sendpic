# SendPic WebView shell — JS bridge methods must survive shrinking if enabled.
-keepclassmembers class app.withpic.send.MainActivity$DownloadBridge {
    @android.webkit.JavascriptInterface <methods>;
}
