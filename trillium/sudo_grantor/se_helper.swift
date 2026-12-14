// Talon sudo grantor: keeps the captain's password sealed by this Mac's Secure Enclave.
//
// The password is encrypted under a key made inside the Secure Enclave. The key
// never leaves it, and macOS lets a program use it only after the captain's
// Touch ID, Apple Watch or login password, each time it is used (user
// presence). No keychain item is made; the sealed file is useless on another
// Mac and without the captain.
//
//   save <file>            reads the password on stdin and seals it into <file> (0600)
//   load <file> <reason>   asks for Touch ID, showing <reason>, then writes the password to stdout
//   gated <file>           exits 4 when <file>'s key refuses to work without the captain; shows nothing
//
// The password is never an argument and never on stderr. Exit codes: 0 done,
// 1 error, 2 the captain did not approve, 3 no saved password, 4 gated.
// se_store.py builds this file with swiftc and runs it.

import CryptoKit
import Foundation
import LocalAuthentication
import Security

let formatVersion = 1
let kdfInfo = Data("Talon sudo grantor password v1".utf8)
let maxPasswordBytes = 1024
let errSecInteractionNotAllowedCode = -25308
let laNotInteractiveCode = -1004

func fail(_ code: Int32, _ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(code)
}

struct Sealed {
    let key: Data  // the Secure Enclave key, wrapped so only this Mac's Secure Enclave can use it
    let ephemeral: Data  // the sender's one-time public key (X9.63)
    let box: Data  // AES-GCM nonce, ciphertext and tag
}

func readSealed(_ path: String) -> Sealed {
    guard FileManager.default.fileExists(atPath: path) else { fail(3, "no password is saved") }
    guard let data = FileManager.default.contents(atPath: path),
        let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
        object["v"] as? Int == formatVersion,
        let key = (object["key"] as? String).flatMap({ Data(base64Encoded: $0) }),
        let ephemeral = (object["ephemeral"] as? String).flatMap({ Data(base64Encoded: $0) }),
        let box = (object["box"] as? String).flatMap({ Data(base64Encoded: $0) })
    else { fail(1, "the saved password file cannot be read") }
    return Sealed(key: key, ephemeral: ephemeral, box: box)
}

func boxKey(_ shared: SharedSecret, ephemeral: Data, recipient: Data) -> SymmetricKey {
    shared.hkdfDerivedSymmetricKey(
        using: SHA256.self, salt: ephemeral, sharedInfo: kdfInfo + recipient, outputByteCount: 32)
}

func writePrivately(_ data: Data, to path: String) {
    let temp = path + ".new"
    unlink(temp)
    let fd = open(temp, O_WRONLY | O_CREAT | O_EXCL, 0o600)
    guard fd >= 0 else { fail(1, "cannot create \(temp): errno \(errno)") }
    let written = data.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
    let synced = fsync(fd)
    close(fd)
    guard written == data.count, synced == 0, rename(temp, path) == 0 else {
        unlink(temp)
        fail(1, "cannot write \(path)")
    }
}

func save(_ path: String) {
    var password = FileHandle.standardInput.readDataToEndOfFile()
    defer { password.resetBytes(in: 0..<password.count) }
    guard !password.isEmpty, password.count <= maxPasswordBytes else {
        fail(1, "the password must be 1 to \(maxPasswordBytes) bytes")
    }
    var problem: Unmanaged<CFError>?
    guard
        let access = SecAccessControlCreateWithFlags(
            nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, [.privateKeyUsage, .userPresence], &problem)
    else { fail(1, "cannot make the Secure Enclave access rule") }
    do {
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey(accessControl: access)
        let sender = P256.KeyAgreement.PrivateKey()
        let shared = try sender.sharedSecretFromKeyAgreement(with: key.publicKey)
        let symmetric = boxKey(
            shared, ephemeral: sender.publicKey.x963Representation, recipient: key.publicKey.x963Representation)
        guard let box = try AES.GCM.seal(password, using: symmetric).combined else {
            fail(1, "sealing the password failed")
        }
        let object: [String: Any] = [
            "v": formatVersion,
            "key": key.dataRepresentation.base64EncodedString(),
            "ephemeral": sender.publicKey.x963Representation.base64EncodedString(),
            "box": box.base64EncodedString(),
        ]
        writePrivately(try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]), to: path)
    } catch {
        fail(1, "the Secure Enclave could not seal the password: \(error)")
    }
}

func enclaveKey(_ sealed: Sealed, _ context: LAContext) -> (SecureEnclave.P256.KeyAgreement.PrivateKey, P256.KeyAgreement.PublicKey) {
    do {
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey(
            dataRepresentation: sealed.key, authenticationContext: context)
        return (key, try P256.KeyAgreement.PublicKey(x963Representation: sealed.ephemeral))
    } catch {
        fail(1, "this Mac's Secure Enclave cannot use the saved key: \(error)")
    }
}

func load(_ path: String, reason: String) {
    let sealed = readSealed(path)
    let context = LAContext()
    context.localizedReason = reason
    let (key, ephemeral) = enclaveKey(sealed, context)
    let shared: SharedSecret
    do {
        shared = try key.sharedSecretFromKeyAgreement(with: ephemeral)  // macOS asks the captain here
    } catch {
        fail(2, "not approved: Touch ID was cancelled, failed or timed out")
    }
    let symmetric = boxKey(shared, ephemeral: sealed.ephemeral, recipient: key.publicKey.x963Representation)
    var password: Data
    do {
        password = try AES.GCM.open(AES.GCM.SealedBox(combined: sealed.box), using: symmetric)
    } catch {
        fail(1, "the saved password could not be decrypted")
    }
    FileHandle.standardOutput.write(password)
    password.resetBytes(in: 0..<password.count)
}

func gated(_ path: String) {
    let sealed = readSealed(path)
    let context = LAContext()
    context.interactionNotAllowed = true  // never shows a prompt
    let (key, ephemeral) = enclaveKey(sealed, context)
    do {
        _ = try key.sharedSecretFromKeyAgreement(with: ephemeral)
    } catch let error as NSError where [errSecInteractionNotAllowedCode, laNotInteractiveCode].contains(error.code) {
        fail(4, "gated: the key works only after the captain's Touch ID, Apple Watch or password")
    } catch {
        fail(1, "the gate check failed: \(error)")
    }
    fail(1, "not gated: the saved key worked without the captain")
}

let args = CommandLine.arguments
switch (args.count, args.count > 1 ? args[1] : "") {
case (3, "save"): save(args[2])
case (4, "load"): load(args[2], reason: args[3])
case (3, "gated"): gated(args[2])
default: fail(1, "usage: save <file> | load <file> <reason> | gated <file>")
}
