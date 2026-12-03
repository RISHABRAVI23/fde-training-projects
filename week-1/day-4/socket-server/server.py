import json
import logging
import socket

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def build_response(status_line: str, body_dict: dict) -> bytes:
    body = json.dumps(body_dict)
    body_bytes = body.encode("utf-8")
    head_lines = [
        f"{status_line}",
        "Content-Type: application/json",
        f"Content-Length: {len(body_bytes)}",
        "Connection: close",
    ]

    head = "\r\n".join(head_lines) + "\r\n\r\n"
    return head.encode("utf-8") + body_bytes


with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
    server.bind(("127.0.0.1", 8080))

    server.listen()

    server.settimeout(1.0)
    print("server running...")
    while True:
        try:
            conn, addr = server.accept()
        except TimeoutError:
            continue
        with conn:
            try:
                raw = conn.recv(4096)
                if raw == "":
                    continue
                print(raw)
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    conn.sendall(
                        build_response(
                            "400 BAD REQUEST",
                            {
                                "error": {
                                    "code": "Bad request",
                                    "message": "Unicode Decode error",
                                }
                            },
                        )
                    )

                request_line = text.partition("\r\n")[0]
                parts = request_line.split()
                if len(parts) != 3:
                    conn.sendall(
                        build_response(
                            "400 BAD REQUEST",
                            {
                                "error": {
                                    "code": "Bad request",
                                    "message": "Bad Request",
                                }
                            },
                        )
                    )

                method, path, version = parts
                path = path.partition("?")[0]
                print(method, "\n", path, "\n", version)

                match (method, path):
                    case ("GET", "/hello"):
                        status_line = "HTTP/1.1 200 OK"
                        body_dict = {"message": "hello"}
                    case (_, "/hello"):
                        status_line = "HTTP/1.1 405 Method Not Allowed"
                        body_dict = {
                            "error": {
                                "code": "Not allowed",
                                "message": f"{method} not allowed.",
                            }
                        }
                    case _:
                        status_line = "HTTP/1.1 404 Not Found"
                        body_dict = {
                            "error": {
                                "code": "not_found",
                                "message": f"No route for {path}",
                            }
                        }
                conn.sendall(build_response(status_line, body_dict))

            except Exception:
                logger.exception("Unhandled error while handling a request")
                try:
                    conn.sendall(
                        build_response(
                            "500 INTERNAL SERVER ERROR",
                            {
                                "error": {
                                    "code": "Internal Server Error",
                                    "message": "Server Error",
                                }
                            },
                        )
                    )
                except OSError:
                    pass
