import base64
import hashlib
import hmac
import json
import time


class InvalidToken(Exception):
    """The token is malformed, wrongly signed or uses an unexpected algorithm."""


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def b64url_decode(text: str) -> bytes:
    padding = -len(text) % 4
    text = text + "=" * padding
    return base64.urlsafe_b64decode(text)


def sign(payload: dict, secret: bytes) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    header_part = b64url_encode(json.dumps(header).encode())
    payload_part = b64url_encode(json.dumps(payload).encode())
    message = header_part + "." + payload_part
    signature = b64url_encode(
        hmac.new(secret, message.encode(), hashlib.sha256).digest()
    )
    return message + "." + signature


def verify(token: str, secret: bytes) -> dict:
    try:
        header_part, payload_part, signature = token.split(".")
    except ValueError:
        raise InvalidToken("wrong number of parts") from None

    try:
        header = json.loads(b64url_decode(header_part).decode())
    except ValueError:
        raise InvalidToken("json error") from None

    if not isinstance(header, dict):
        raise InvalidToken("invalid header format") from None

    if header.get("alg") != "HS256":
        raise InvalidToken("algorithm mismatch") from None

    message = header_part + "." + payload_part
    sig = b64url_encode(hmac.new(secret, message.encode(), hashlib.sha256).digest())
    if hmac.compare_digest(sig.encode(), signature.encode()):
        try:
            payload = json.loads(b64url_decode(payload_part).decode())
        except ValueError:
            raise InvalidToken("json error") from None
        if not isinstance(payload, dict):
            raise InvalidToken("invalid payload format") from None
        try:
            if isinstance(payload["exp"], (int, float)) and not isinstance(
                payload["exp"], bool
            ):
                if payload["exp"] <= time.time():
                    raise InvalidToken("token expired") from None
            else:
                raise InvalidToken("invalid expiry") from None
        except KeyError:
            raise InvalidToken("no expiry") from None
        return payload
    else:
        raise InvalidToken("signature doesnt match") from None


if __name__ == "__main__":
    # print(sign({"hi":"hello"}, b"secret"))
    # header_part, payload_part, signature = sign({"sub": "rishab"}, b"demo-secret").split(".")
    # print(json.loads(b64url_decode(payload_part)))

    secret = b"demo-secret"
    token = sign({"sub": "rishab", "exp": int(time.time()) + 60}, secret)
    print(verify(token, secret))
