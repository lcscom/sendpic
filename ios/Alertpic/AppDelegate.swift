import UIKit
import UserNotifications

@main
final class AppDelegate: UIResponder, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    var window: UIWindow?
    private let web = WebViewController()

    func application(_ app: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        let ack = UNNotificationAction(identifier: "ACK", title: "확인", options: [])
        center.setNotificationCategories([UNNotificationCategory(identifier: "ALERT", actions: [ack], intentIdentifiers: [], options: [])])
        window = UIWindow(frame: UIScreen.main.bounds)
        window?.backgroundColor = UIColor(white: 244 / 255, alpha: 1)
        window?.rootViewController = web
        window?.makeKeyAndVisible()
        web.registerIfAllowed()
        return true
    }

    func applicationDidBecomeActive(_ app: UIApplication) { web.registerIfAllowed() }

    func application(_ app: UIApplication, open url: URL, options: [UIApplication.OpenURLOptionsKey: Any] = [:]) -> Bool {
        web.open(link: url)
        return true
    }

    func application(_ app: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        web.token = token.map { String(format: "%02x", $0) }.joined()
    }

    func application(_ app: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NSLog("push register: %@", error.localizedDescription)
    }

    // 앱을 보고 있을 때도 배너와 소리로 알린다. 지금 열어 둔 채팅방의 메시지는 겹쳐 띄우지 않는다.
    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification, withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        let go = n.request.content.userInfo["go"] as? String
        done(go != nil && go == web.fragment ? [] : [.banner, .list, .sound, .badge])
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse, withCompletionHandler done: @escaping () -> Void) {
        let info = r.notification.request.content.userInfo
        if r.actionIdentifier == "ACK", let s = info["ack"] as? String, let url = URL(string: s), let server = Server.url, s.hasPrefix(server + "/") {
            var q = URLRequest(url: url, timeoutInterval: 15)
            q.httpMethod = "POST"
            URLSession.shared.dataTask(with: q) { _, res, _ in
                DispatchQueue.main.async {
                    if (res as? HTTPURLResponse)?.statusCode != 200 { self.failed() }
                    done()
                }
            }.resume()
            return
        }
        if let go = info["go"] as? String { web.jump(go) }
        done()
    }

    private func failed() {
        let c = UNMutableNotificationContent()
        c.title = "확인을 보내지 못했어요"
        c.body = "앱을 열어 다시 확인하세요."
        c.sound = .default
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
    }
}

enum Server {
    static var url: String? {
        get { UserDefaults.standard.string(forKey: "server") }
        set { UserDefaults.standard.set(newValue, forKey: "server") }
    }

    /// https 주소만 받는다. 도메인만 적어도 된다. 시뮬레이터에서는 맥 안의 서버도 허용한다.
    static func clean(_ input: String) -> String? {
        let t = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, let u = URLComponents(string: t.contains("://") ? t : "https://" + t), let host = u.host?.lowercased(), !host.isEmpty, u.user == nil,
              host.range(of: "^[a-z0-9.-]+$", options: .regularExpression) != nil else { return nil }
        var ok = u.scheme?.lowercased() == "https"
        #if targetEnvironment(simulator)
        if u.scheme == "http" && host == "localhost" { ok = true }
        #endif
        guard ok, let scheme = u.scheme?.lowercased() else { return nil }
        return "\(scheme)://\(host)" + (u.port.map { ":\($0)" } ?? "")
    }
}
