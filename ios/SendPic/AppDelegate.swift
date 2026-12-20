import UIKit

/// 샌드픽(SendPic) iOS 셸 — https://s.withpic.app 을 WKWebView 로 띄운다.
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?
    private let web = WebViewController()

    static var baseURL: URL {
        let s = (Bundle.main.object(forInfoDictionaryKey: "SendPicBaseURL") as? String) ?? "https://s.withpic.app"
        return URL(string: s) ?? URL(string: "https://s.withpic.app")!
    }

    static var appVersion: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "1.0.0"
    }

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        window = UIWindow(frame: UIScreen.main.bounds)
        window?.rootViewController = web
        window?.makeKeyAndVisible()
        return true
    }
}
