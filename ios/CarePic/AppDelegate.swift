import UIKit

/// 케어픽(CarePic) iOS 셸 — https://care.withpic.app 을 WKWebView 로 띄운다.
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?
    private let web = WebViewController()

    static var baseURL: URL {
        let s = (Bundle.main.object(forInfoDictionaryKey: "CarePicBaseURL") as? String) ?? "https://care.withpic.app"
        return URL(string: s) ?? URL(string: "https://care.withpic.app")!
    }

    static var appVersion: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "1.0"
    }

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        window = UIWindow(frame: UIScreen.main.bounds)
        window?.rootViewController = web
        window?.makeKeyAndVisible()
        return true
    }
}
