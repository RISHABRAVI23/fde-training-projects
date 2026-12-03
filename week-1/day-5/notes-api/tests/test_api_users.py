"""POST /users, plus the generic error shapes (404 unknown path, 405 wrong method)."""

import uuid

from fastapi.testclient import TestClient


def assert_error(response_json: dict[str, object], code: str) -> None:
    error = response_json["error"]
    assert isinstance(error, dict)
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["details"], list)


def test_create_user_201_and_returns_secret_id_once(client: TestClient) -> None:
    response = client.post("/users", json={"username": "Rishab"})
    assert response.status_code == 201
    data = response.json()
    assert set(data) == {"id", "username", "created_at"}
    assert data["username"] == "rishab"
    assert uuid.UUID(data["id"]).version == 7
    assert data["created_at"].endswith("Z")
    assert "location" not in response.headers  # there's no endpoint for reading a user


def test_duplicate_username_409_case_insensitive(client: TestClient) -> None:
    client.post("/users", json={"username": "rishab"})
    response = client.post("/users", json={"username": "RISHAB"})
    assert response.status_code == 409
    assert_error(response.json(), "username_taken")


def test_invalid_username_422_with_field_details(client: TestClient) -> None:
    response = client.post("/users", json={"username": "a b"})
    assert response.status_code == 422
    assert_error(response.json(), "validation_error")
    assert response.json()["error"]["details"][0]["field"] == "username"


def test_missing_username_problem_is_required(client: TestClient) -> None:
    response = client.post("/users", json={})
    assert response.status_code == 422
    assert response.json()["error"]["details"] == [
        {"field": "username", "problem": "required"}
    ]


def test_unknown_field_422(client: TestClient) -> None:
    response = client.post("/users", json={"username": "rishab", "id": "x"})
    assert response.status_code == 422


def test_malformed_json_422(client: TestClient) -> None:
    response = client.post(
        "/users", content=b'{"username": ', headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert_error(response.json(), "validation_error")


def test_unknown_path_404_in_contract_shape(client: TestClient) -> None:
    response = client.get("/nope")
    assert response.status_code == 404
    assert_error(response.json(), "not_found")


def test_wrong_method_405_with_allow_header(client: TestClient) -> None:
    response = client.get("/users")  # /users only supports POST
    assert response.status_code == 405
    assert_error(response.json(), "method_not_allowed")
    assert "POST" in response.headers["allow"]
