import Foundation
import PushKit

/// iOS PushKit VoIP wake-up stub.
/// Apple iOS 13+ strictly requires calling CXProvider.reportNewIncomingCall synchronously
/// inside pushRegistry(_:didReceiveIncomingPushWith:for:completion:) or the OS terminates the app.
final class PushKitManager: NSObject, PKPushRegistryDelegate {
    private let registry = PKPushRegistry(queue: .main)
    private let callKit: CallKitManager

    init(callKit: CallKitManager) {
        self.callKit = callKit
        super.init()
        registry.delegate = self
        registry.desiredPushTypes = [.voIP]
    }

    func pushRegistry(_ registry: PKPushRegistry, didUpdate pushCredentials: PKPushCredentials, for type: PKPushType) {
        let tokenHex = pushCredentials.token.map { String(format: "%02x", $0) }.joined()
        // TODO: POST tokenHex to control-api bound to the subscriber's Ed25519 device key
        print("[PushKit] VoIP token updated (len=\(tokenHex.count))")
    }

    func pushRegistry(
        _ registry: PKPushRegistry,
        didReceiveIncomingPushWith payload: PKPushPayload,
        for type: PKPushType,
        completion: @escaping () -> Void
    ) {
        guard type == .voIP else {
            completion()
            return
        }
        let dict = payload.dictionaryPayload
        let uuidStr = dict["call_uuid"] as? String ?? UUID().uuidString
        let uuid = UUID(uuidString: uuidStr) ?? UUID()
        let caller = dict["caller_name"] as? String ?? "Call_Helper User"
        let handle = dict["caller_uri"] as? String ?? "sip:unknown@callhelper.local"

        callKit.reportIncomingCall(uuid: uuid, handle: handle, displayName: caller) { _ in
            completion()
        }
    }
}
