import UIKit
import WebKit

/// https://care.withpic.app 을 띄우는 WKWebView 셸.
/// - 안전 영역: 웹뷰를 상태바·홈 인디케이터 안쪽에 고정하고 남는 여백은 웹 배경색(#F4F5F7 / 어두운 모드 #0F1114)으로 채운다.
/// - 내 위치: 웹의 navigator.geolocation 요청 → Info.plist 의 NSLocationWhenInUseUsageDescription 으로
///   시스템 위치 권한 대화상자가 뜬다(iOS 16+ 기본 동작).
/// - 마이크(말로 10초 돌봄일지): 웹의 getUserMedia 요청 → requestMediaCapturePermissionFor 에서
///   케어픽 도메인만 마이크를 허용한다(NSMicrophoneUsageDescription).
/// - 외부 링크(고용24·노인일자리여기 등)는 사파리로, 전화(tel:)·문자(sms:)·메일(mailto:)·지도(geo:)는 시스템 앱으로 연다.
final class WebViewController: UIViewController, WKNavigationDelegate, WKUIDelegate {

    private var webView: WKWebView!
    private var speech: SpeechBridge!
    private let baseURL = AppDelegate.baseURL
    private var ownHost: String { (baseURL.host ?? "care.withpic.app").lowercased() }

    // MARK: - View

    override func loadView() {
        let container = UIView()
        container.backgroundColor = WebViewController.dynamicBackground

        let cfg = WKWebViewConfiguration()
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.applicationNameForUserAgent = "CarePicIOS/\(AppDelegate.appVersion)"

        let own = ownHost
        speech = SpeechBridge { $0 == own || $0.hasSuffix("." + own) }
        speech.install(in: cfg)

        webView = WKWebView(frame: .zero, configuration: cfg)
        speech.attach(webView)
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.backgroundColor = .clear
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        webView.scrollView.contentInset = .zero
        webView.scrollView.keyboardDismissMode = .interactive
        webView.underPageBackgroundColor = WebViewController.dynamicBackground

        container.addSubview(webView)
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: container.safeAreaLayoutGuide.topAnchor),
            webView.bottomAnchor.constraint(equalTo: container.safeAreaLayoutGuide.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
        ])
        view = container
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        webView.load(URLRequest(url: baseURL))
    }

    private static var dynamicBackground: UIColor {
        UIColor { trait in
            if trait.userInterfaceStyle == .dark {
                // 웹의 어두운 화면 배경(--page) #0F1114
                return UIColor(red: 15.0 / 255.0, green: 17.0 / 255.0, blue: 20.0 / 255.0, alpha: 1)
            }
            // 웹의 밝은 화면 배경(--page) #F4F5F7
            return UIColor(red: 244.0 / 255.0, green: 245.0 / 255.0, blue: 247.0 / 255.0, alpha: 1)
        }
    }

    // MARK: - Navigation

    private func isOwnHost(_ host: String) -> Bool {
        host == ownHost || host.hasSuffix("." + ownHost)
    }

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
            if isOwnHost(host) {
                decisionHandler(.allow)
                return
            }
            // 고용24·노인일자리여기 등 외부 사이트는 사파리로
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
        if scheme == "blob" || scheme == "data" || scheme == "javascript" {
            decisionHandler(.cancel)
            return
        }
        // tel: · sms: · mailto: · geo: 등 시스템 앱
        UIApplication.shared.open(url, options: [:], completionHandler: nil)
        decisionHandler(.cancel)
    }

    // 메모리가 모자라 웹 화면이 꺼지면 흰 화면으로 남지 않게 다시 연다
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if webView.url == nil {
            webView.load(URLRequest(url: baseURL))
        } else {
            webView.reload()
        }
    }

    // target=_blank / window.open
    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            let host = (url.host ?? "").lowercased()
            if isOwnHost(host) {
                webView.load(URLRequest(url: url))
            } else {
                UIApplication.shared.open(url)
            }
        }
        return nil
    }

    // MARK: - 마이크 권한 (말로 10초 돌봄일지)

    @available(iOS 15.0, *)
    func webView(_ webView: WKWebView,
                 requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let host = origin.host.lowercased()
        if isOwnHost(host) && type == .microphone {
            decisionHandler(.grant)
        } else {
            decisionHandler(.deny)
        }
    }

    // MARK: - WKUIDelegate (JS 대화상자)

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

    // MARK: - 실패 / 오프라인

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
        let dark = traitCollection.userInterfaceStyle == .dark
        let bg = dark ? "#0f1114" : "#f4f5f7"
        let fg = dark ? "#f1f3f5" : "#121417"
        let sub = dark ? "#b3bac3" : "#4a505a"
        let html = """
        <!doctype html><html lang="ko"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <style>
          html,body{height:100%;margin:0}
          body{display:flex;align-items:center;justify-content:center;text-align:center;background:\(bg);color:\(fg);
            font-family:-apple-system,BlinkMacSystemFont,"Pretendard","Apple SD Gothic Neo",sans-serif}
          .box{padding:24px;max-width:340px}
          .ico{font-size:46px;line-height:1}
          h1{font-size:20px;margin:14px 0 6px;letter-spacing:-.02em}
          p{color:\(sub);font-size:14px;margin:0 0 20px}
          a{display:inline-block;padding:13px 26px;border-radius:14px;background:#0a7f60;color:#fff;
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

    private func showAlert(title: String, message: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self, self.presentedViewController == nil else { return }
            let a = UIAlertController(title: title, message: message, preferredStyle: .alert)
            a.addAction(UIAlertAction(title: "확인", style: .default))
            self.present(a, animated: true)
        }
    }
}
