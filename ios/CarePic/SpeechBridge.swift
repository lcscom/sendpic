import AVFoundation
import Speech
import WebKit

/// 웹의 speech.js 가 쓰는 말하기 다리. 안드로이드의 SpeechBridge 와 같은 약속을 지킨다.
/// 웹 → 앱: window.CarePicSpeechNative.start(lang) / stop()
/// 앱 → 웹: window.__carepicSpeech('partial' | 'final' | 'error' | 'end', 글)
final class SpeechBridge: NSObject, WKScriptMessageHandler {

    static let name = "carepicSpeech"

    private weak var webView: WKWebView?
    private let isOwnHost: (String) -> Bool
    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var recognizer: SFSpeechRecognizer?
    private var turn = 0 // 몇 번째 듣기인지. 끝난 듣기의 늦은 답을 버린다
    private var tapped = false

    init(isOwnHost: @escaping (String) -> Bool) {
        self.isOwnHost = isOwnHost
        super.init()
    }

    /// 한국어 음성 인식이 있는 아이폰에서만 다리를 놓는다. 없으면 웹이 글로 쓰기를 보여 준다.
    func install(in configuration: WKWebViewConfiguration) {
        guard SFSpeechRecognizer(locale: Locale(identifier: "ko-KR")) != nil else { return }
        let js = """
        window.CarePicSpeechNative = {
          start: function (lang) { window.webkit.messageHandlers.\(SpeechBridge.name).postMessage({ act: 'start', lang: String(lang || 'ko-KR') }); },
          stop: function () { window.webkit.messageHandlers.\(SpeechBridge.name).postMessage({ act: 'stop' }); }
        };
        """
        configuration.userContentController.addUserScript(
            WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        configuration.userContentController.add(self, name: SpeechBridge.name)
    }

    func attach(_ webView: WKWebView) { self.webView = webView }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == SpeechBridge.name,
              message.frameInfo.isMainFrame,
              isOwnHost(message.frameInfo.securityOrigin.host.lowercased()),
              let body = message.body as? [String: Any],
              let act = body["act"] as? String else { return }
        if act == "start" {
            start(lang: body["lang"] as? String ?? "ko-KR")
        } else if act == "stop" {
            finishAudio() // 들은 데까지 글로 바꾸고 끝낸다
        }
    }

    // MARK: - 듣기

    private func start(lang: String) {
        cancel()
        turn += 1
        let mine = turn
        SFSpeechRecognizer.requestAuthorization { [weak self] status in
            DispatchQueue.main.async {
                guard let self = self, self.turn == mine else { return }
                guard status == .authorized else { self.fail("not-allowed"); return }
                AVAudioSession.sharedInstance().requestRecordPermission { [weak self] ok in
                    DispatchQueue.main.async {
                        guard let self = self, self.turn == mine else { return }
                        if ok { self.listen(lang: lang, turn: mine) } else { self.fail("not-allowed") }
                    }
                }
            }
        }
    }

    private func listen(lang: String, turn mine: Int) {
        guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: lang)) else {
            fail("language-not-supported")
            return
        }
        guard recognizer.isAvailable else {
            fail("network")
            return
        }
        self.recognizer = recognizer

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        self.request = request

        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.record, mode: .measurement, options: .duckOthers)
            try session.setActive(true, options: .notifyOthersOnDeactivation)
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            guard format.sampleRate > 0, format.channelCount > 0 else {
                fail("audio-capture")
                return
            }
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
                request.append(buffer)
            }
            tapped = true
            engine.prepare()
            try engine.start()
        } catch {
            fail("audio-capture")
            return
        }

        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self = self, self.turn == mine else { return }
                if let result = result {
                    let text = result.bestTranscription.formattedString
                    if result.isFinal {
                        if !text.isEmpty { self.tell("final", text) }
                        self.end()
                        return
                    }
                    if !text.isEmpty { self.tell("partial", text) }
                }
                // 말이 없어 끝난 것은 오류로 알리지 않는다. 웹이 계속 듣는 중이면 다시 시작한다
                if error != nil { self.end() }
            }
        }
    }

    // MARK: - 끝내기

    private func finishAudio() {
        stopEngine()
        request?.endAudio()
        if task == nil { end() }
    }

    private func stopEngine() {
        if engine.isRunning { engine.stop() }
        if tapped {
            engine.inputNode.removeTap(onBus: 0)
            tapped = false
        }
    }

    private func cancel() {
        stopEngine()
        task?.cancel()
        task = nil
        request = nil
        recognizer = nil
    }

    private func fail(_ code: String) {
        tell("error", code)
        end()
    }

    private func end() {
        turn += 1
        cancel()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        tell("end", "")
    }

    private func tell(_ kind: String, _ text: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [kind, text]),
              let args = String(data: data, encoding: .utf8) else { return }
        webView?.evaluateJavaScript("window.__carepicSpeech&&window.__carepicSpeech.apply(null,\(args))", completionHandler: nil)
    }
}
