from hashlib import sha256
from uuid import uuid4


def session_reference(kind, timestamp, *, stable=False):
    stamp = timestamp.strftime("%y%m%d-%H%M%S")
    suffix = sha256(timestamp.isoformat().encode("ascii")).hexdigest()[:8] if stable else uuid4().hex[:8]
    return f"IR-{kind}-{stamp}-{suffix.upper()}"
