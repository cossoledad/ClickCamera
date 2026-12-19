"""HTTP Basic over TLS. Verify only the board account, via the local PAM socket."""
import base64
from collections import deque
import hmac
import secrets
import socket
import threading
import time


def check_password(password):
    # The service runs with NoNewPrivileges. A separate unprivileged process
    # can invoke pam_unix's standard setgid helper for its own account.
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(7)
        client.connect("/run/clickcamera-pam.sock")
        client.sendall(password)
        client.shutdown(socket.SHUT_WR)
        result = client.recv(1)
        if result not in (b"0", b"1"):
            raise OSError("PAM verifier unavailable")
        return result == b"1"


class Account:
    def __init__(self):
        self.key = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.accepted = b""
        self.expires = 0
        self.failures = deque()

    def authorize(self, header):
        if not header or len(header) > 1024:
            return 401
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "basic":
            return 401
        try:
            name, _, password = base64.b64decode(token, validate=True).partition(b":")
            password.decode("utf8")
        except ValueError:
            return 401
        if name != b"radxa" or not 0 < len(password) <= 512 or b"\0" in password:
            return 401
        # Every frame still requires Authorization. Cache only a keyed digest
        # for a fixed interval, never a password or a reusable browser cookie.
        digest = hmac.digest(self.key, password, "sha256")
        with self.lock:
            now = time.monotonic()
            if now < self.expires and hmac.compare_digest(digest, self.accepted):
                return 200
            while self.failures and now - self.failures[0] >= 60:
                self.failures.popleft()
            if len(self.failures) >= 6:
                return 429
            try:
                ok = check_password(password)
            except OSError:
                return 503
            if not ok:
                self.failures.append(time.monotonic())
                return 401
            self.accepted = digest
            self.expires = time.monotonic() + 60
            return 200
