"""GET /notes?q=... over HTTP: ranked hits, each with a snippet; no snippet when not searching."""

from fastapi.testclient import TestClient

from tests.conftest import make_user


def post(
    client: TestClient, headers: dict[str, str], title: str, body: str = ""
) -> dict:  # type: ignore[type-arg]
    response = client.post(
        "/notes", json={"title": title, "body": body, "tags": []}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def test_a_search_hit_carries_a_snippet(client: TestClient) -> None:
    me = make_user(client)
    post(client, me, "groceries", "eggs, bread and fresh milk from the market")
    post(client, me, "unrelated")

    data = client.get("/notes", params={"q": "milk"}, headers=me).json()

    assert data["total"] == 1
    assert "«milk»" in data["items"][0]["snippet"]


def test_search_results_are_best_match_first(client: TestClient) -> None:
    me = make_user(client)
    post(client, me, "milk run")  # word in the title (older)
    post(client, me, "groceries", "milk and eggs")  # word only in the body (newer)

    data = client.get("/notes", params={"q": "milk"}, headers=me).json()

    assert [n["title"] for n in data["items"]] == ["milk run", "groceries"]


def test_without_q_there_is_no_snippet_key_at_all(client: TestClient) -> None:
    me = make_user(client)
    post(client, me, "milk")

    items = client.get("/notes", headers=me).json()["items"]

    assert "snippet" not in items[0]


def test_a_blank_q_is_the_same_as_no_q(client: TestClient) -> None:
    me = make_user(client)
    post(client, me, "milk")

    data = client.get("/notes", params={"q": "  "}, headers=me).json()

    assert data["total"] == 1 and "snippet" not in data["items"][0]


def test_single_note_responses_never_have_a_snippet(client: TestClient) -> None:
    me = make_user(client)
    note = post(client, me, "milk")

    assert "snippet" not in note
    assert "snippet" not in client.get(f"/notes/{note['id']}", headers=me).json()


def test_a_search_only_returns_notes_the_caller_may_read(client: TestClient) -> None:
    rishab = make_user(client, "rishab")
    priya = make_user(client, "priya")
    post(client, rishab, "private milk")

    assert (
        client.get("/notes", params={"q": "milk"}, headers=priya).json()["total"] == 0
    )


def test_strange_search_text_is_a_normal_answer_not_an_error(
    client: TestClient,
) -> None:
    me = make_user(client)
    post(client, me, "plain")

    for hostile in ["'; DROP TABLE notes; --", "& | ! ( ) :*", '"', "\\", "%"]:
        response = client.get("/notes", params={"q": hostile}, headers=me)
        assert response.status_code == 200, hostile
