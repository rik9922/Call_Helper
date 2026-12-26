import Foundation
import CallKit

/// iOS CallKit integration stub for native lock-screen ringing on SIM-less Wi-Fi devices.
final class CallKitManager: NSObject, CXProviderDelegate {
    private let provider: CXProvider
    private let callController = CXCallController()

    override init() {
        let config = CXProviderConfiguration(localizedName: "Call_Helper")
        config.supportsVideo = false
        config.maximumCallsPerCallGroup = 1
        config.supportedHandleTypes = [.generic, .phoneNumber]
        self.provider = CXProvider(configuration: config)
        super.init()
        provider.setDelegate(self, queue: nil)
    }

    /// MUST be invoked synchronously inside PushKit didReceiveIncomingPushWith on iOS 13+.
    func reportIncomingCall(uuid: UUID, handle: String, displayName: String, completion: @escaping (Error?) -> Void) {
        let update = CXCallUpdate()
        update.remoteHandle = CXHandle(type: .generic, value: handle)
        update.localizedCallerName = displayName
        update.hasVideo = false
        provider.reportNewIncomingCall(with: uuid, update: update, completion: completion)
    }

    func endCall(uuid: UUID) {
        let action = CXEndCallAction(call: uuid)
        callController.request(CXTransaction(action: action)) { _ in }
    }

    func providerDidReset(_ provider: CXProvider) {
        // TODO: Tear down active SIP.js WebRTC sessions
    }

    func provider(_ provider: CXProvider, perform action: CXAnswerCallAction) {
        // TODO: Bridge to SIP.js Invitation.accept() and configure AVAudioSession
        action.fulfill()
    }

    func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
        // TODO: Bridge to SIP.js Session.bye() / reject()
        action.fulfill()
    }

    func provider(_ provider: CXProvider, perform action: CXSetMutedCallAction) {
        // TODO: Bridge to WebRTC sender track mute toggle
        action.fulfill()
    }
}
