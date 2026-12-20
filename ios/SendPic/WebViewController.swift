import UIKit
import WebKit

/// https://s.withpic.app 을 띄우는 WKWebView 셸.
/// - 안전 영역: 웹이 viewport-fit=cover + env(safe-area-inset-*) 로 직접 처리한다.
/// - 파일 업로드(<input type="file">)는 WKWebView 기본 동작(사진/카메라/파일 선택)을 그대로 쓴다.
/// - 파일 다운로드: http(s) 는 WKDownloadDelegate, blob:/data: 는 주입 스크립트가
///   window.webkit.messageHandlers.sendpic 으로 청크(base64) 전달 → UIActivityViewController 공유/저장 시트.
final class WebViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler {

    private var webView: WKWebView!
    private let baseURL = AppDelegate.baseURL

    // WKDownload 별 저장 경로
    private var destinations: [ObjectIdentifier: URL] = [:]

    // blob:/data: 다운로드 버퍼
    private var dlHandle: FileHandle?
    private var dlURL: URL?
    private var dlFailed = false

    // MARK: - View

    override func loadView() {
        let cfg = WKWebViewConfiguration()
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.applicationNameForUserAgent = "SendPicIOS/\(AppDelegate.appVersion)"

        let ucc = WKUserContentController()
        ucc.add(self, name: "sendpic")
        let hook = WKUserScript(source: WebViewController.hooksJS, injectionTime: .atDocumentEnd, forMainFrameOnly: true)
        ucc.addUserScript(hook)
        cfg.userContentController = ucc

        webView = WKWebView(frame: .zero, configuration: cfg)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.backgroundColor = .clear
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        webView.scrollView.contentInset = .zero
        webView.underPageBackgroundColor = WebViewController.dynamicBackground
        view = webView
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        let rc = UIRefreshControl()
        rc.addTarget(self, action: #selector(pullToRefresh(_:)), for: .valueChanged)
        webView.scrollView.refreshControl = rc
        webView.load(URLRequest(url: baseURL))
    }

    @objc private func pullToRefresh(_ rc: UIRefreshControl) {
        webView.reload()
        rc.endRefreshing()
    }

    private static var dynamicBackground: UIColor {
        UIColor { trait in
            if trait.userInterfaceStyle == .dark {
                return UIColor(red: 11.0 / 255.0, green: 16.0 / 255.0, blue: 36.0 / 255.0, alpha: 1)
            }
            return UIColor(red: 238.0 / 255.0, green: 241.0 / 255.0, blue: 250.0 / 255.0, alpha: 1)
        }
    }

    // MARK: - Navigation

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        let scheme = (url.scheme ?? "").lowercased()
        if scheme == "http" || scheme == "https" {
            let host = (url.host ?? "").lowercased()
            let inApp = host == (baseURL.host ?? "").lowercased()
                || host == "kakao.com" || host.hasSuffix(".kakao.com") || host.hasSuffix(".kakaocdn.net")
            if inApp {
                // PDF 미리보기(/p/…)는 WebView 가 PDF 를 그리지 못하므로 사파리로
                if host == (baseURL.host ?? "").lowercased() && url.path.hasPrefix("/p/") {
                    UIApplication.shared.open(url)
                    decisionHandler(.cancel)
                    return
                }
                decisionHandler(.allow)
                return
            }
            if navigationAction.navigationType == .linkActivated || navigationAction.targetFrame == nil {
                UIApplication.shared.open(url)
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.cancel)
            return
        }
        if scheme == "about" {
            decisionHandler(.allow)
            return
        }
        if scheme == "blob" || scheme == "data" {
            // blob:/data: 다운로드는 주입 스크립트가 가로채 처리한다.
            decisionHandler(.cancel)
            return
        }
        // 카카오톡 등 외부 앱 스킴
        if scheme == "kakaotalk" || scheme == "kakaokompassauth" || scheme == "kakaoplus" || scheme == "kakaolink" {
            UIApplication.shared.open(url, options: [:]) { [weak self] ok in
                if !ok {
                    DispatchQueue.main.async {
                        self?.showAlert(title: "샌드픽", message: "카카오톡 앱이 설치되어 있지 않아요. 웹에서 로그인해 주세요.")
                    }
                }
            }
        } else {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
        }
        decisionHandler(.cancel)
    }

    // target=_blank / window.open
    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            let host = (url.host ?? "").lowercased()
            if host == (baseURL.host ?? "").lowercased() || host.hasSuffix(".kakao.com") {
                webView.load(URLRequest(url: url))
            } else {
                UIApplication.shared.open(url)
            }
        }
        return nil
    }

    // ------------------------------------------------------------------ 다운로드 (http/https)
    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        guard navigationResponse.isForMainFrame else {
            decisionHandler(.allow)
            return
        }
        if let http = navigationResponse.response as? HTTPURLResponse {
            let cd = (http.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased()
            let path = http.url?.path ?? ""
            if cd.contains("attachment") || path.hasPrefix("/d/") {
                decisionHandler(.download)
                return
            }
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload,
                  decideDestinationUsing response: URLResponse,
                  suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("SendPicDownloads", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let dest = dir.appendingPathComponent(Self.sanitizeName(suggestedFilename))
            try? FileManager.default.removeItem(at: dest)
            destinations[ObjectIdentifier(download)] = dest
            completionHandler(dest)
        } catch {
            completionHandler(nil)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let url = destinations.removeValue(forKey: ObjectIdentifier(download)) else { return }
        presentShare(url: url)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        destinations.removeValue(forKey: ObjectIdentifier(download))
        showAlert(title: "다운로드하지 못했어요", message: error.localizedDescription)
    }

    // ------------------------------------------------------------------ blob:/data: 다운로드 (JS → 네이티브)
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "sendpic",
              let body = message.body as? [String: Any],
              let type = body["type"] as? String else { return }
        switch type {
        case "downloadStart":
            let dir = FileManager.default.temporaryDirectory.appendingPathComponent("SendPicDownloads", isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let url = dir.appendingPathComponent(Self.sanitizeName(body["name"] as? String ?? "sendpic-download"))
            try? FileManager.default.removeItem(at: url)
            FileManager.default.createFile(atPath: url.path, contents: nil)
            dlHandle = try? FileHandle(forWritingTo: url)
            dlURL = url
            dlFailed = false
            if dlHandle == nil { dlFailed = true }

        case "downloadChunk":
            guard !dlFailed,
                  let data = body["data"] as? String,
                  let decoded = Data(base64Encoded: data, options: .ignoreUnknownCharacters) else {
                dlFailed = true
                return
            }
            do {
                try dlHandle?.write(contentsOf: decoded)
            } catch {
                dlFailed = true
            }

        case "downloadFinish":
            try? dlHandle?.close()
            dlHandle = nil
            let url = dlURL
            dlURL = nil
            let failed = dlFailed
            dlFailed = false
            if failed {
                if let u = url { try? FileManager.default.removeItem(at: u) }
                showAlert(title: "다운로드하지 못했어요", message: "파일을 저장하지 못했어요. 다시 시도해 주세요.")
            } else if let u = url {
                presentShare(url: u)
            }

        case "downloadFail":
            try? dlHandle?.close()
            dlHandle = nil
            if let u = dlURL { try? FileManager.default.removeItem(at: u) }
            dlURL = nil
            dlFailed = false
            showAlert(title: "다운로드하지 못했어요", message: "파일을 저장하지 못했어요. 다시 시도해 주세요.")

        case "alert":
            showAlert(title: "샌드픽", message: body["message"] as? String ?? "")

        default:
            break
        }
    }

    // ------------------------------------------------------------------ WKUIDelegate
    func webView(_ webView: WKWebView,
                 runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        let a = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "확인", style: .default) { _ in completionHandler() })
        present(a, animated: true)
    }

    func webView(_ webView: WKWebView,
                 runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        let a = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "취소", style: .cancel) { _ in completionHandler(false) })
        a.addAction(UIAlertAction(title: "확인", style: .default) { _ in completionHandler(true) })
        present(a, animated: true)
    }

    func webView(_ webView: WKWebView,
                 runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        let a = UIAlertController(title: nil, message: prompt, preferredStyle: .alert)
        a.addTextField { $0.text = defaultText }
        a.addAction(UIAlertAction(title: "취소", style: .cancel) { _ in completionHandler(nil) })
        a.addAction(UIAlertAction(title: "확인", style: .default) { _ in completionHandler(a.textFields?.first?.text) })
        present(a, animated: true)
    }

    // ------------------------------------------------------------------ 실패 / 오프라인
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if ignoreNavigationError(error) { return }
        showOffline()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if ignoreNavigationError(error) { return }
        showOffline()
    }

    private func ignoreNavigationError(_ error: Error) -> Bool {
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain && ns.code == NSURLErrorCancelled { return true }
        if ns.domain == "WebKitErrorDomain" && (ns.code == 102 || ns.code == 204) { return true }
        return false
    }

    private func showOffline() {
        let html = """
        <!doctype html><html lang="ko"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
        <style>
          :root{color-scheme:light dark}
          html,body{height:100%;margin:0}
          body{display:flex;align-items:center;justify-content:center;text-align:center;background:#EEF1FA;color:#121633;
            font-family:-apple-system,BlinkMacSystemFont,"Pretendard","Apple SD Gothic Neo",sans-serif}
          @media (prefers-color-scheme:dark){body{background:#0B1024;color:#EEF0FF}p{color:#B3B9DA}}
          .box{padding:24px;max-width:340px}
          .ico{font-size:46px;line-height:1}
          h1{font-size:20px;margin:14px 0 6px;letter-spacing:-.02em}
          p{color:#8A90AD;font-size:14px;margin:0 0 20px}
          a{display:inline-block;padding:13px 26px;border-radius:14px;background:#4558F0;color:#fff;
            text-decoration:none;font-weight:700;font-size:15px}
        </style></head>
        <body><div class="box"><div class="ico">📡</div>
        <h1>연결할 수 없어요</h1>
        <p>네트워크 상태를 확인한 뒤 다시 시도해 주세요.</p>
        <a href="\(baseURL.absoluteString)">다시 시도</a>
        </div></body></html>
        """
        webView.loadHTMLString(html, baseURL: baseURL)
    }

    // ------------------------------------------------------------------ 공유/저장 시트 · 알림
    private func presentShare(url: URL) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            let vc = UIActivityViewController(activityItems: [url], applicationActivities: nil)
            if let pop = vc.popoverPresentationController {
                pop.sourceView = self.webView
                pop.sourceRect = CGRect(x: self.webView.bounds.midX, y: self.webView.bounds.maxY - 80, width: 0, height: 0)
            }
            self.present(vc, animated: true)
        }
    }

    private func showAlert(title: String, message: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self, self.presentedViewController == nil else { return }
            let a = UIAlertController(title: title, message: message, preferredStyle: .alert)
            a.addAction(UIAlertAction(title: "확인", style: .default))
            self.present(a, animated: true)
        }
    }

    private static func sanitizeName(_ raw: String) -> String {
        let base = raw.components(separatedBy: "/").last ?? raw
        var s = (base.components(separatedBy: "\\").last ?? base).trimmingCharacters(in: .whitespacesAndNewlines)
        let bad = CharacterSet(charactersIn: "\u{0000}\u{0001}\u{0002}\u{0003}\u{0004}\u{0005}\u{0006}\u{0007}\u{0008}\u{0009}\u{000A}\u{000B}\u{000C}\u{000D}\u{000E}\u{000F}\u{0010}\u{0011}\u{0012}\u{0013}\u{0014}\u{0015}\u{0016}\u{0017}\u{0018}\u{0019}\u{001A}\u{001B}\u{001C}\u{001D}\u{001E}\u{001F}<>:\"|?*")
        s = s.components(separatedBy: bad).joined(separator: "_")
        s = s.trimmingCharacters(in: CharacterSet(charactersIn: ". "))
        if s.isEmpty { return "sendpic-download" }
        if s.count > 120 {
            let ext = (s as NSString).pathExtension
            let stem = (s as NSString).deletingPathExtension
            s = String(stem.prefix(100)) + (ext.isEmpty ? "" : "." + ext)
        }
        return s
    }

    // ------------------------------------------------------------------ 주입 스크립트
    private static let hooksJS = #"""
    (function(){
      if (window.__spNativeHooks) return;
      window.__spNativeHooks = true;
      var bridge = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.sendpic;
      if (!bridge) return;
      function start(blob, name){
        if (blob.size > 250 * 1024 * 1024) {
          bridge.postMessage({type:'alert', message:'파일이 너무 커요. 파일 하나씩 받거나 브라우저에서 내려받아 주세요.'});
          return;
        }
        var CH = 384 * 1024;
        bridge.postMessage({type:'downloadStart', name: name || 'sendpic-download', mime: blob.type || 'application/octet-stream'});
        function next(off){
          if (off >= blob.size) { bridge.postMessage({type:'downloadFinish'}); return; }
          var r = new FileReader();
          r.onload = function(){ var s = String(r.result); var i = s.indexOf(','); bridge.postMessage({type:'downloadChunk', data: s.slice(i + 1)}); next(off + CH); };
          r.onerror = function(){ bridge.postMessage({type:'downloadFail'}); };
          r.readAsDataURL(blob.slice(off, Math.min(off + CH, blob.size)));
        }
        next(0);
      }
      function grab(a){
        if (!a) return false;
        var href = a.getAttribute('href') || '';
        if (href.indexOf('blob:') !== 0 && href.indexOf('data:') !== 0) return false;
        var name = a.getAttribute('download') || 'sendpic-download';
        fetch(href).then(function(r){ return r.blob(); }).then(function(b){ start(b, name); }).catch(function(){ bridge.postMessage({type:'downloadFail'}); });
        return true;
      }
      var orig = HTMLAnchorElement.prototype.click;
      HTMLAnchorElement.prototype.click = function(){ if (grab(this)) return; return orig.apply(this, arguments); };
      document.addEventListener('click', function(e){
        var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
        if (a && grab(a)) { e.preventDefault(); e.stopPropagation(); }
      }, true);
    })();
    """#
}
