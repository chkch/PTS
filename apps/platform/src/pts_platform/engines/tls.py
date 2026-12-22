"""TLS against the loopback Mock.

The engine trusts the authority the Mock announced and nothing less.
"""

import ssl
from pathlib import Path

from .truth import valid_counts

TLS_VERSIONS = frozenset({"1.2", "1.3"})
AUTHORITY_FILE = "ca.pem"
AUTHORITY_ENV = {
    "SSL_CERT_FILE": AUTHORITY_FILE,
    # Also replace the default trust directories on Linux, which Go reads in addition
    # to SSL_CERT_FILE. The run creates an empty directory alongside its private CA.
    "SSL_CERT_DIR": "empty-certs",
    "GODEBUG": "x509sslcertoverrideplatform=1",
}


def authority_pem(secure: bool, ca_pem: str | None) -> str | None:
    """The authority a run hands to the engine, or None for a plaintext run.

    A run over https or wss must carry the authority the Mock announced, and a plaintext
    run must not carry one. The certificate is always verified against that authority;
    the engine is never told to skip the check.
    """
    if secure and ca_pem is None:
        raise ValueError("TLS_AUTHORITY_REQUIRED")
    if not secure:
        if ca_pem is not None:
            raise ValueError("TLS_AUTHORITY_UNEXPECTED")
        return None
    if not isinstance(ca_pem, str) or len(ca_pem) > 65536 or ca_pem.count("-----BEGIN ") != 1:
        raise ValueError("TLS_AUTHORITY_INVALID")
    try:
        der = ssl.PEM_cert_to_DER_cert(ca_pem)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=ca_pem)
        # Some Python distributions preload trust anchors even on a fresh SSLContext.
        if der not in context.get_ca_certs(binary_form=True):
            raise ValueError
    except (ValueError, ssl.SSLError):
        raise ValueError("TLS_AUTHORITY_INVALID") from None
    return ca_pem


def authority_env(workdir: Path, pem: str | None) -> dict:
    """The environment the engine verifies a TLS Mock with: the authority, on disk.

    Go reads SSL_CERT_FILE on macOS only when x509sslcertoverrideplatform is on; a program
    whose module predates Go 1.27, such as k6 2.4.0, starts with it off. Without that
    setting macOS verifies against the keychain alone and refuses the Mock's authority.
    """
    if pem is None:
        return {}
    authority = workdir / AUTHORITY_FILE
    authority.write_text(pem)
    authority.chmod(0o600)
    (workdir / AUTHORITY_ENV["SSL_CERT_DIR"]).mkdir(mode=0o700)
    return AUTHORITY_ENV.copy()


def tls_truth_reason(secure: bool, mock: dict, expected_requests: int) -> str | None:
    """Check business traffic separately from config/stats calls in the version totals."""
    truth = mock.get("tls", {})
    if not isinstance(truth, dict):
        return "TLS_TRUTH_MISMATCH"
    handshakes = truth.get("handshakes", 0)
    business = truth.get("business_requests", 0)
    versions = truth.get("requests")
    if versions is None:
        versions = {}
    if type(handshakes) is not int or type(business) is not int or not isinstance(versions, dict):
        return "TLS_TRUTH_MISMATCH"
    if not secure:
        return "TLS_TRUTH_MISMATCH" if handshakes or business or versions else None
    if (
        handshakes <= 0
        or business <= 0
        or business != expected_requests
        or not versions.keys() <= TLS_VERSIONS
        or not valid_counts(versions, *versions)
        or sum(versions.values()) < business
    ):
        return "TLS_TRUTH_MISMATCH"
    return None
