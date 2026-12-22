"""The grantor's password, sealed by this Mac's Secure Enclave (se_helper.swift).

The password is kept only encrypted, in ~/.config/talon-sudo-grantor/password.sealed,
under a key made inside the Secure Enclave that never leaves it. macOS lets a
program use that key only after the captain's Touch ID, Apple Watch or login
password, each time, so no program, Talon included, can read the password
silently. No keychain item is used.

The password goes to the helper on its stdin and comes back on its stdout
pipe, straight into Talon's memory. It is never an argument, never in a file
except sealed, and never in an error text. The helper is built from
se_helper.swift with swiftc on first use, into
~/.config/talon-sudo-grantor/bin/<source digest>/. No Talon import.
"""

import contextlib
import hashlib
import os
import subprocess

STORE_DIR = os.path.expanduser("~/.config/talon-sudo-grantor")
SEALED_PATH = os.path.join(STORE_DIR, "password.sealed")
HELPER_SOURCE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "se_helper.swift"
)
HELPER_NAME = "Talon sudo grantor"  # macOS may name the asking program by it in the Touch ID window
SWIFTC = "/usr/bin/swiftc"
LOAD_TIMEOUT = 60  # seconds the Touch ID window may wait for the captain
EXIT_NOT_APPROVED, EXIT_NONE_SAVED, EXIT_GATED = 2, 3, 4


class StoreError(Exception):
    """The store failed. Its text never holds the password."""


class NotApproved(StoreError):
    """The captain did not approve: Touch ID was cancelled, failed or timed out."""


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def helper(source=HELPER_SOURCE, store_dir=STORE_DIR):
    """The helper program's path, built from its source when that source is new."""
    with open(source, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:16]
    folder = os.path.join(store_dir, "bin", digest)
    exe = os.path.join(folder, HELPER_NAME)
    if os.path.isfile(exe) and os.access(exe, os.X_OK):
        return exe
    for path in (store_dir, os.path.join(store_dir, "bin"), folder):
        _private_dir(path)
    temp = exe + ".build"
    try:
        out = subprocess.run(
            [SWIFTC, "-o", temp, source], capture_output=True, text=True, timeout=300
        )
    except Exception as e:
        raise StoreError(f"building the Secure Enclave helper failed: {e}") from None
    if out.returncode != 0:
        raise StoreError(
            f"building the Secure Enclave helper failed: {out.stderr.strip()[-300:]}"
        )
    os.replace(temp, exe)
    return exe


def _run(args, data=None, timeout=30):
    """(exit code, stdout bytes, stderr text). data goes in on stdin."""
    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, err = proc.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return None, b"", "timed out"
    return proc.returncode, out, err.decode("utf-8", "replace").strip()[-300:]


def exists(path=SEALED_PATH):
    return os.path.isfile(path)


def save(secret, path=SEALED_PATH, exe=None):
    """Seal the password into path, replacing any saved one. It is kept only when
    the Secure Enclave then refuses to open it without the captain."""
    exe = exe or helper()
    _private_dir(os.path.dirname(path))
    data = bytearray(secret.encode("utf-8"))
    try:
        code, _, err = _run([exe, "save", path], data)
    finally:
        data[:] = bytes(len(data))
    if (
        code != 0
    ):  # the helper replaces path only after a whole write, so a saved one stays
        raise StoreError(f"sealing the password failed: {err}")
    try:
        guarded = gated(path, exe)
    except StoreError as e:
        delete(path)
        raise StoreError(
            f"the gate check failed, so the password was not kept: {e}"
        ) from None
    if not guarded:
        delete(path)
        raise StoreError(
            "the sealed password opened without Touch ID, so it was not kept"
        )


def load(reason, path=SEALED_PATH, exe=None, timeout=LOAD_TIMEOUT):
    """The saved password, after macOS asks the captain for Touch ID showing reason.
    None when no password is saved. Raises NotApproved when the captain does not approve.
    """
    if not exists(path):
        return None
    exe = exe or helper()
    code, out, err = _run([exe, "load", path, reason], timeout=timeout)
    if code == 0:
        try:
            return out.decode("utf-8")
        finally:
            out = None
    if code is None:
        raise NotApproved(f"Touch ID was not answered within {timeout} seconds")
    if code == EXIT_NONE_SAVED:
        return None
    if code == EXIT_NOT_APPROVED:
        raise NotApproved(err)
    raise StoreError(err)


def gated(path=SEALED_PATH, exe=None):
    """True when the saved key refuses to work without the captain. Shows nothing on screen."""
    exe = exe or helper()
    code, _, err = _run([exe, "gated", path])
    if code == EXIT_GATED:
        return True
    if err.startswith("not gated"):
        return False
    raise StoreError(err)


def delete(path=SEALED_PATH):
    """Delete the sealed password. True when one was there."""
    with contextlib.suppress(FileNotFoundError):
        os.remove(path + ".new")
    try:
        os.remove(path)
    except FileNotFoundError:
        return False
    return True
