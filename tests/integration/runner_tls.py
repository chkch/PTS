import subprocess


def certificates(directory):
    def openssl(*args, **kwargs):
        return subprocess.run(
            ["openssl", *args],
            cwd=directory,
            check=True,
            capture_output=True,
            **kwargs,
        ).stdout

    def ca(name):
        openssl(
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-subj",
            f"/CN={name}",
            "-days",
            "2",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout",
            f"{name}.key",
            "-out",
            f"{name}.pem",
        )
        return (directory / f"{name}.pem").read_bytes()

    def leaf(name, issuer, purpose):
        openssl(
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-subj",
            f"/CN={name}",
            "-keyout",
            f"{name}.key",
            "-out",
            f"{name}.csr",
        )
        extensions = directory / f"{name}.ext"
        extensions.write_text(f"extendedKeyUsage={purpose}\nsubjectAltName=DNS:localhost\n")
        openssl(
            "x509",
            "-req",
            "-in",
            f"{name}.csr",
            "-CA",
            f"{issuer}.pem",
            "-CAkey",
            f"{issuer}.key",
            "-CAcreateserial",
            "-days",
            "1",
            "-extfile",
            extensions.name,
            "-out",
            f"{name}.pem",
        )
        return (directory / f"{name}.key").read_bytes(), (directory / f"{name}.pem").read_bytes()

    runner_ca = ca("runner-ca")
    gateway_ca = ca("gateway-ca")
    return (
        runner_ca,
        gateway_ca,
        {
            "server": leaf("server", "gateway-ca", "serverAuth"),
            "n1": leaf("n1", "runner-ca", "clientAuth"),
            "n2": leaf("n2", "runner-ca", "clientAuth"),
            "unknown": leaf("unknown", "runner-ca", "clientAuth"),
            "foreign": leaf("foreign", "gateway-ca", "clientAuth"),
        },
    )
