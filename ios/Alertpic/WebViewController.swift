import AuthenticationServices
import CryptoKit
import UIKit
import UserNotifications
import WebKit

/// 서버의 웹 화면을 띄우고, 알림·로그인·파일 저장은 아이폰 기능으로 처리한다.
final class WebViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKDownloadDelegate, ASWebAuthenticationPresentationContextProviding {
    private var web: WKWebView?
    private var auth: ASWebAuthenticationSession?
    private var pending: String?
    private var loaded = false
    private var files: [WKDownload: URL] = [:]
    var token: String? { didSet { report() } }
    var fragment: String? { web?.url?.fragment }

    private var dark = false { didSet { view.backgroundColor = dark ? UIColor(white: 20 / 255, alpha: 1) : UIColor(white: 244 / 255, alpha: 1); setNeedsStatusBarAppearanceUpdate() } }
    override var preferredStatusBarStyle: UIStatusBarStyle { dark ? .lightContent : .darkContent }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(white: 244 / 255, alpha: 1)
        if Server.url != nil { load("/") }
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        if Server.url == nil && presentedViewController == nil { askServer() }
    }

    // MARK: 서버 주소

    private func askServer(_ note: String? = nil) {
        let a = UIAlertController(title: "알림픽 서버 주소", message: note ?? "회사나 팀에서 쓰는 알림픽 서버 주소를 입력하세요.", preferredStyle: .alert)
        a.addTextField { f in
            f.placeholder = "alert.example.com"
            f.text = Server.url.flatMap { URL(string: $0)?.host }
            f.keyboardType = .URL
            f.autocapitalizationType = .none
            f.autocorrectionType = .no
        }
        a.addAction(UIAlertAction(title: "연결", style: .default) { [weak self, weak a] _ in
            guard let s = Server.clean(a?.textFields?.first?.text ?? "") else { self?.askServer("https 주소를 입력하세요. 예: alert.example.com"); return }
            Server.url = s
            self?.load("/")
        })
        present(a, animated: true)
    }

    // MARK: 웹 화면

    private func load(_ path: String) {
        guard let base = Server.url, let url = URL(string: base + path) else { return askServer() }
        let w = web ?? make()
        loaded = false
        w.load(URLRequest(url: url))
    }

    private func make() -> WKWebView {
        let c = WKWebViewConfiguration()
        c.allowsInlineMediaPlayback = true
        c.mediaTypesRequiringUserActionForPlayback = []
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1"
        c.applicationNameForUserAgent = "Version/17.0 Mobile/15E148 Safari/604.1 AlertpicApp/ios \(version)"
        c.userContentController.add(Weak(self), name: "alertpic")
        let w = WKWebView(frame: view.bounds, configuration: c)
        w.navigationDelegate = self
        w.uiDelegate = self
        w.allowsBackForwardNavigationGestures = true
        w.scrollView.contentInsetAdjustmentBehavior = .never
        w.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(w)
        NSLayoutConstraint.activate([w.topAnchor.constraint(equalTo: view.topAnchor), w.bottomAnchor.constraint(equalTo: view.bottomAnchor), w.leadingAnchor.constraint(equalTo: view.leadingAnchor), w.trailingAnchor.constraint(equalTo: view.trailingAnchor)])
        web = w
        return w
    }

    private func ours(_ u: URL) -> Bool {
        guard let base = Server.url, let b = URL(string: base) else { return false }
        return u.scheme == b.scheme && u.host?.lowercased() == b.host && u.port == b.port
    }

    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler done: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { return done(.cancel) }
        if u.scheme == "blob" || u.scheme == "about" { return done(.allow) }
        if ours(u) {
            if a.shouldPerformDownload { return done(.download) }
            if a.targetFrame?.isMainFrame != false, ["/auth/google", "/auth/kakao", "/auth/oidc"].contains(u.path) { login(u); return done(.cancel) }
            return done(.allow)
        }
        if a.targetFrame?.isMainFrame != false, u.scheme != "javascript", u.scheme != "file", u.scheme != "data" { UIApplication.shared.open(u) }
        done(.cancel)
    }

    /// 음성 메시지: 우리 서버 화면의 마이크 요청만 허용한다. 처음에는 아이폰이 따로 묻는다.
    func webView(_ w: WKWebView, requestMediaCapturePermissionFor o: WKSecurityOrigin, initiatedByFrame f: WKFrameInfo, type: WKMediaCaptureType, decisionHandler done: @escaping (WKPermissionDecision) -> Void) {
        guard type == .microphone, f.isMainFrame, let u = f.request.url, ours(u) else { return done(.deny) }
        done(.grant)
    }

    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if let u = a.request.url, ["https", "http"].contains(u.scheme ?? "") { UIApplication.shared.open(u) }
        return nil
    }

    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        loaded = true
        report()
        if let p = pending { pending = nil; jump(p) }
    }

    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        let code = (e as NSError).code
        if code == NSURLErrorCancelled || (e as NSError).domain == "WebKitErrorDomain" { return }
        guard presentedViewController == nil else { return }
        let a = UIAlertController(title: "서버에 연결할 수 없어요", message: "인터넷 연결을 확인하세요.", preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "다시 시도", style: .default) { [weak self] _ in self?.load("/") })
        a.addAction(UIAlertAction(title: "서버 주소 바꾸기", style: .cancel) { [weak self] _ in self?.askServer() })
        present(a, animated: true)
    }

    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { w.reload() }

    func jump(_ path: String) {
        guard let w = web, loaded, let d = try? JSONSerialization.data(withJSONObject: [path]), let s = String(data: d, encoding: .utf8) else { pending = path; return }
        w.evaluateJavaScript("window.alertpicGo ? alertpicGo(\(s)[0]) : (location.hash = \(s)[0])")
    }

    // MARK: 로그인. 구글이 앱 안의 웹 화면 로그인을 막으므로 시스템 로그인 창에서 하고 세션만 넘겨받는다.

    private func login(_ u: URL) {
        var raw = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, raw.count, &raw) == errSecSuccess else { return }
        let verifier = Self.b64(Data(raw))
        let app = Self.b64(Data(SHA256.hash(data: Data(verifier.utf8))))
        guard var c = URLComponents(url: u, resolvingAgainstBaseURL: false) else { return }
        c.queryItems = (c.queryItems ?? []) + [URLQueryItem(name: "app", value: app)]
        guard let url = c.url else { return }
        let s = ASWebAuthenticationSession(url: url, callbackURLScheme: "alertpic") { [weak self] back, _ in
            guard let self, let back else { return }
            let q = URLComponents(url: back, resolvingAgainstBaseURL: false)?.queryItems
            if back.host == "login", let code = q?.first(where: { $0.name == "code" })?.value, code.range(of: "^[A-Za-z0-9_-]+$", options: .regularExpression) != nil {
                self.load("/auth/app?code=\(code)&v=\(verifier)")
            } else { self.open(link: back) }
        }
        s.presentationContextProvider = self
        s.prefersEphemeralWebBrowserSession = false
        auth = s
        s.start()
    }

    private static func b64(_ d: Data) -> String { d.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "") }

    func presentationAnchor(for s: ASWebAuthenticationSession) -> ASPresentationAnchor { view.window ?? ASPresentationAnchor() }

    /// alertpic://open?server=…&path=… 초대 링크 등에서 앱으로 넘어온 경우
    func open(link: URL) {
        guard link.scheme == "alertpic", link.host == "open", let q = URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems else { return }
        var path = q.first { $0.name == "path" }?.value ?? "/"
        if !path.hasPrefix("/") || path.hasPrefix("//") { path = "/" }
        path = path.addingPercentEncoding(withAllowedCharacters: .urlFragmentAllowed.union(CharacterSet(charactersIn: "#%"))) ?? "/"
        let server = q.first { $0.name == "server" }?.value.flatMap(Server.clean)
        if server == nil || server == Server.url { if Server.url != nil { load(path) }; return }
        let go = { [weak self] in Server.url = server; self?.load(path) }
        let a = UIAlertController(title: "이 서버에 연결할까요?", message: URL(string: server!)?.host, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "연결", style: .default) { _ in go() })
        a.addAction(UIAlertAction(title: "취소", style: .cancel) { [weak self] _ in if Server.url == nil { self?.askServer() } })
        if let p = presentedViewController { p.dismiss(animated: false) { self.present(a, animated: true) } } else { present(a, animated: true) }
    }

    // MARK: 웹 화면과 주고받기

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        guard m.frameInfo.isMainFrame, let u = m.frameInfo.request.url, ours(u), let o = m.body as? [String: Any], let type = o["type"] as? String else { return }
        switch type {
        case "permission":
            UNUserNotificationCenter.current().getNotificationSettings { s in
                DispatchQueue.main.async {
                    if s.authorizationStatus == .denied, let u = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(u); return }
                    UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in DispatchQueue.main.async { self.registerIfAllowed(); self.report() } }
                }
            }
        case "state": registerIfAllowed(); report()
        case "theme": dark = o["dark"] as? Bool ?? false
        case "stop": UIApplication.shared.unregisterForRemoteNotifications(); token = nil
        default: break
        }
    }

    func registerIfAllowed() {
        UNUserNotificationCenter.current().getNotificationSettings { s in
            if s.authorizationStatus == .authorized || s.authorizationStatus == .provisional { DispatchQueue.main.async { UIApplication.shared.registerForRemoteNotifications() } }
        }
    }

    private func report() {
        UNUserNotificationCenter.current().getNotificationSettings { s in
            DispatchQueue.main.async {
                let push = s.authorizationStatus == .authorized || s.authorizationStatus == .provisional ? "granted" : s.authorizationStatus == .denied ? "denied" : "unknown"
                var o: [String: Any] = ["push": push, "device": UIDevice.current.model]
                if let t = self.token { o["token"] = t }
                guard self.loaded, let d = try? JSONSerialization.data(withJSONObject: o), let j = String(data: d, encoding: .utf8) else { return }
                self.web?.evaluateJavaScript("window.alertpicState && alertpicState(\(j))")
            }
        }
    }

    // MARK: 파일 저장

    func webView(_ w: WKWebView, navigationAction a: WKNavigationAction, didBecome d: WKDownload) { d.delegate = self }
    func webView(_ w: WKWebView, navigationResponse r: WKNavigationResponse, didBecome d: WKDownload) { d.delegate = self }

    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename name: String, completionHandler done: @escaping (URL?) -> Void) {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let f = dir.appendingPathComponent((name as NSString).lastPathComponent)
        files[d] = f
        done(f)
    }

    func downloadDidFinish(_ d: WKDownload) {
        guard let f = files.removeValue(forKey: d) else { return }
        let s = UIActivityViewController(activityItems: [f], applicationActivities: nil)
        s.popoverPresentationController?.sourceView = view
        s.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.maxY - 60, width: 0, height: 0)
        present(s, animated: true)
    }

    func download(_ d: WKDownload, didFailWithError e: Error, resumeData: Data?) { files[d] = nil }
}

/// 웹 화면이 컨트롤러를 붙잡아 메모리에서 못 내려오는 일을 막는다
private final class Weak: NSObject, WKScriptMessageHandler {
    private weak var target: WKScriptMessageHandler?
    init(_ t: WKScriptMessageHandler) { target = t }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) { target?.userContentController(c, didReceive: m) }
}
