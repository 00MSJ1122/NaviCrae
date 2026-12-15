"""Explicit trust material for this user-specified teaching host; no global TLS overrides."""

import hashlib
import ssl
from pathlib import Path
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.paths import ROOT

FINGERPRINT = "7cedaedd5971c645a99c986e21fe0744bd4c7281a68f8220d5326d43f47f795e"


def teaching_host_context(ca_file, code):
    try:
        path = Path(ca_file)
        if not path.is_absolute():
            path = ROOT / path
        pem = path.read_text(encoding="utf-8")
        der = ssl.PEM_cert_to_DER_cert(pem)
        if hashlib.sha256(der).hexdigest() != FINGERPRINT:
            raise ValueError("unconfirmed trust material")
        return ssl.create_default_context(cafile=str(path))
    except (OSError, ValueError, ssl.SSLError):
        raise HubError(code, 409) from None
