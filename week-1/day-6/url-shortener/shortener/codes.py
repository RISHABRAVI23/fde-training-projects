"""Short code generation (DESIGN.md section 5): 8 random characters from A-Z a-z 0-9.

`secrets`, not `random`: `random` is predictable (its next output can be worked out from earlier
ones), which would let someone guess codes. 62^8 ≈ 2.2 × 10^14 possible codes.
"""

import secrets
import string

ALPHABET = string.ascii_letters + string.digits  # 52 letters + 10 digits = 62
CODE_LENGTH = 8
CODE_PATTERN = r"^[A-Za-z0-9]{8}$"  # the same rule as the CHECK on links.code


def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
