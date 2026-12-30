// An app around a page, as Home Assistant's is. It opens the address it is given, and taps: iphone.py says what.
import UIKit
import WebKit

@main class App: UIResponder, UIApplicationDelegate {
  static var turned = UIInterfaceOrientationMask.portrait

  func application(_: UIApplication, supportedInterfaceOrientationsFor _: UIWindow?) -> UIInterfaceOrientationMask { App.turned }

  func application(_: UIApplication, configurationForConnecting s: UISceneSession, options _: UIScene.ConnectionOptions) -> UISceneConfiguration {
    let c = UISceneConfiguration(name: nil, sessionRole: s.role)
    c.delegateClass = Page.self
    return c
  }
}

class Page: UIResponder, UIWindowSceneDelegate, WKScriptMessageHandler {
  var window: UIWindow?

  func scene(_ scene: UIScene, willConnectTo _: UISceneSession, options _: UIScene.ConnectionOptions) {
    let given = CommandLine.arguments, c = WKWebViewConfiguration()
    c.allowsInlineMediaPlayback = true
    c.mediaTypesRequiringUserActionForPlayback = .audio
    c.userContentController.add(self, name: "finger")
    let web = WKWebView(frame: .zero, configuration: c), v = UIViewController()
    v.view = web
    web.scrollView.contentInsetAdjustmentBehavior = .never // Home Assistant's page fills the whole screen, too
    window = UIWindow(windowScene: scene as! UIWindowScene)
    window!.rootViewController = v
    window!.makeKeyAndVisible()
    web.load(URLRequest(url: URL(string: given[1] + "&saving=\(ProcessInfo.processInfo.isLowPowerModeEnabled)")!))
    // (What an app runs in a page this way counts as the user's own doing.)
    for (n, what) in given[2].split(separator: ",").enumerated() {
      DispatchQueue.main.asyncAfter(deadline: .now() + 14 + 14 * Double(n)) { web.evaluateJavaScript("tap('\(what)')") { _, _ in } }
    }
    if given.contains("lying") { // somebody turns the phone, with the camera open
      DispatchQueue.main.asyncAfter(deadline: .now() + 21) {
        App.turned = .landscapeRight
        v.setNeedsUpdateOfSupportedInterfaceOrientations()
        (scene as! UIWindowScene).requestGeometryUpdate(.iOS(interfaceOrientations: .landscapeRight)) { print($0) }
      }
    }
  }

  /// A real finger: down at x, y, and up again; or first to another place, in so many seconds.
  func userContentController(_: WKUserContentController, didReceive m: WKScriptMessage) {
    typealias At = @convention(c) (NSObject, Selector, CGPoint, UIWindow, @escaping @convention(block) () -> Void) -> Void
    typealias To = @convention(c) (NSObject, Selector, CGPoint, TimeInterval, UIWindow, @escaping @convention(block) () -> Void) -> Void
    let down = NSSelectorFromString("touchDown:window:completionBlock:"), up = NSSelectorFromString("liftUp:window:completionBlock:")
    let move = NSSelectorFromString("moveToPoint:duration:window:completionBlock:")
    guard let p = m.body as? [Double], let kind = NSClassFromString("_WKTouchEventGenerator") as? NSObject.Type, kind.instancesRespond(to: down),
          let hand = kind.perform(NSSelectorFromString("sharedTouchEventGenerator"))?.takeUnretainedValue() as? NSObject, let w = window
    else { return m.webView!.evaluateJavaScript("frames[0].say('NO FINGER')") { _, _ in } }
    let from = CGPoint(x: p[0], y: p[1]), to = p.count > 2 ? CGPoint(x: p[2], y: p[3]) : from
    unsafeBitCast(hand.method(for: down), to: At.self)(hand, down, from, w) {}
    for n in 1...12 where p.count > 2 { // (in steps, or the page only sees where it ends)
      let k = CGFloat(n) / 12, on = CGPoint(x: from.x + (to.x - from.x) * k, y: from.y + (to.y - from.y) * k)
      DispatchQueue.main.asyncAfter(deadline: .now() + p[4] * Double(k)) { unsafeBitCast(hand.method(for: move), to: To.self)(hand, move, on, 0, w) {} }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + (p.count > 2 ? p[4] + 0.3 : 0.08)) {
      unsafeBitCast(hand.method(for: up), to: At.self)(hand, up, to, w) {}
    }
  }
}
