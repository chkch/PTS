"""Bind a mutually authenticated Runner certificate to a provisioned node."""

import re
import ssl
from collections.abc import Mapping
from hashlib import sha256

import grpc
from pydantic import TypeAdapter

from pts_platform.leases.models import Id


class RunnerCertificates:
    def __init__(self, certificate_nodes: Mapping[str, str]):
        nodes = dict(certificate_nodes)
        if not nodes or any(re.fullmatch(r"[0-9a-f]{64}", digest) is None for digest in nodes):
            raise ValueError("Expected lowercase SHA-256 certificate fingerprints")
        node_id = TypeAdapter(Id)
        for node in nodes.values():
            node_id.validate_python(node)
        self._nodes = nodes

    def require_node(self, context: grpc.ServicerContext) -> str:
        certificates = context.auth_context().get("x509_pem_cert", ())
        if len(certificates) == 1:
            digest = sha256(ssl.PEM_cert_to_DER_cert(certificates[0].decode("ascii"))).hexdigest()
            node = self._nodes.get(digest)
            if node is not None:
                return node
        context.abort(grpc.StatusCode.UNAUTHENTICATED, "RUNNER_CERTIFICATE_NOT_MAPPED")
