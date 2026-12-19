"""Bind a scratch review to its observed physical location and digest.

The CLI supplies this function to the review service so confirmation cannot
be transferred between sidecars that share the same logical task name.
"""

import hashlib
from pathlib import Path


def confirmation(path: Path, digest: str) -> str:
    """Bind the observed contents to exactly one physical task location.

    Parameters
    ----------
    path : Path
        Validated task location.
    digest : str
        Fingerprint from a read-only observation.

    Returns
    -------
    str
        Confirmation token for this task and observation.
    """
    identity = f"{path}:{digest}"
    return hashlib.sha256(identity.encode()).hexdigest()
