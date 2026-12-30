// An app around a page, as Home Assistant's is. It opens the address it is given, and taps: iphone.py says what.
import UIKit
import WebKit

@main class App: UIResponder, UIApplicationDelegate {
  var window: UIWindow?

  func application(_: UIApplication, didFinishLaunchingWithOptions _: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
    let c = WKWebViewConfiguration()
    c.allowsInlineMediaPlayback = true
    c.mediaTypesRequiringUserActionForPlayback = .audio
    let web = WKWebView(frame: UIScreen.main.bounds, configuration: c), v = UIViewController()
    v.view = web
    window = UIWindow(frame: UIScreen.main.bounds)
    window!.rootViewController = v
    window!.makeKeyAndVisible()
    let saving = ProcessInfo.processInfo.isLowPowerModeEnabled
    web.load(URLRequest(url: URL(string: CommandLine.arguments[1] + "&saving=\(saving)")!))
    // (What an app runs in a page this way counts as the user's own doing.)
    for (n, what) in CommandLine.arguments[2].split(separator: ",").enumerated() {
      DispatchQueue.main.asyncAfter(deadline: .now() + 14 + 14 * Double(n)) { web.evaluateJavaScript("tap('\(what)')") { _, _ in } }
    }
    return true
  }
}