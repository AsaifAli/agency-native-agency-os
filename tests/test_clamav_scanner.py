import hashlib
import socket

import pytest

from app.clamav_scanner import ClamAVScanError, ClamAVScanner


class FakeSocket:
    def __init__(self, response):
        self.response = response
        self.sent = []
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def settimeout(self, _timeout):
        pass
    def sendall(self, payload):
        self.sent.append(payload)
    def recv(self, _size):
        value, self.response = self.response, b""
        return value


class FakeSocketModule:
    SOCK_STREAM = socket.SOCK_STREAM
    def __init__(self, responses, addresses=None):
        self.responses = list(responses)
        self.addresses = addresses or ["172.20.0.10"]
        self.connections = []
    def getaddrinfo(self, host, port, type):
        return [(socket.AF_INET, type, 6, "", (address, port)) for address in self.addresses]
    def create_connection(self, address, timeout):
        item = FakeSocket(self.responses.pop(0))
        self.connections.append((address, timeout, item))
        return item


def test_clamav_scanner_returns_exact_version_bound_clean_evidence():
    fake = FakeSocketModule([b"ClamAV 1.4.2\\0", b"stream: OK\\0"])
    scanner = ClamAVScanner(host="clamav", socket_module=fake)
    content = b"synthetic artifact"
    digest = hashlib.sha256(content).hexdigest()
    result = scanner.scan(
        content=content, object_version="version-7", sha256=digest,
        byte_size=len(content),
    )
    assert result == {
        "status": "clean", "scanner": "ClamAV", "version": "ClamAV 1.4.2",
        "object_version": "version-7", "sha256": digest, "byte_size": len(content),
    }
    assert fake.connections[0][2].sent == [b"zVERSION\\0"]
    stream = fake.connections[1][2].sent[0]
    assert stream.startswith(b"zINSTREAM\\0")
    assert stream.endswith(b"\\0\\0\\0\\0")


def test_clamav_scanner_marks_detected_content_infected():
    fake = FakeSocketModule([b"ClamAV 1.4.2\\0", b"stream: Eicar-Test-Signature FOUND\\0"])
    scanner = ClamAVScanner(host="clamav", socket_module=fake)
    content = b"synthetic artifact"
    digest = hashlib.sha256(content).hexdigest()
    result = scanner.scan(
        content=content, object_version="version-7", sha256=digest,
        byte_size=len(content),
    )
    assert result["status"] == "infected"


def test_clamav_scanner_rejects_public_dns_resolution_before_connecting():
    fake = FakeSocketModule([], addresses=["8.8.8.8"])
    scanner = ClamAVScanner(host="clamav", socket_module=fake)
    content = b"synthetic artifact"
    with pytest.raises(ClamAVScanError, match="private network"):
        scanner.scan(
            content=content, object_version="version-7",
            sha256=hashlib.sha256(content).hexdigest(), byte_size=len(content),
        )
    assert fake.connections == []


def test_clamav_scanner_rejects_integrity_mismatch_and_oversized_content():
    fake = FakeSocketModule([b"ClamAV 1.4.2\\0", b"stream: OK\\0"])
    scanner = ClamAVScanner(host="clamav", max_bytes=1024, socket_module=fake)
    with pytest.raises(ClamAVScanError, match="integrity"):
        scanner.scan(
            content=b"bad", object_version="version-7", sha256="0" * 64, byte_size=3,
        )
    with pytest.raises(ClamAVScanError, match="integrity"):
        scanner.scan(
            content=b"x" * 1025, object_version="version-7",
            sha256=hashlib.sha256(b"x" * 1025).hexdigest(), byte_size=1025,
        )
    assert fake.connections == []


def test_clamav_scanner_fails_closed_on_uncertain_verdict():
    fake = FakeSocketModule([b"ClamAV 1.4.2\\0", b"stream: ERROR\\0"])
    scanner = ClamAVScanner(host="clamav", socket_module=fake)
    content = b"synthetic artifact"
    with pytest.raises(ClamAVScanError, match="uncertain"):
        scanner.scan(
            content=content, object_version="version-7",
            sha256=hashlib.sha256(content).hexdigest(), byte_size=len(content),
        )
