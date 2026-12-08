"""The ORM models produce the intended tables, constraints and indexes in a real Postgres."""

from notes_api.db import Base, make_engine
from sqlalchemy import inspect

from tests.helpers import TEST_DATABASE_URL


def test_models_create_the_expected_schema() -> None:
    engine = make_engine(TEST_DATABASE_URL)
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            # In Postgres, CREATE TABLE is transactional: rolling back removes the tables again.
            Base.metadata.drop_all(conn)  # start from nothing inside this transaction
            Base.metadata.create_all(conn)
            insp = inspect(conn)

            assert set(insp.get_table_names()) >= {
                "users",
                "notes",
                "tags",
                "note_tags",
            }
            assert insp.get_pk_constraint("note_tags")["constrained_columns"] == [
                "note_id",
                "tag_id",
            ]
            checks = {c["name"] for c in insp.get_check_constraints("notes")}
            assert checks == {"notes_title_length", "notes_body_length"}
            assert {c["name"] for c in insp.get_check_constraints("users")} == {
                "users_username_format",
                "users_email_lowercase",
                "users_account_complete",
                "users_role_values",
            }
            assert "users_email_key" in {
                u["name"] for u in insp.get_unique_constraints("users")
            }
            indexes = {i["name"] for i in insp.get_indexes("notes")}
            assert {"notes_created_at_id_idx", "notes_author_id_idx"} <= indexes
            assert "note_tags_tag_id_idx" in {
                i["name"] for i in insp.get_indexes("note_tags")
            }
            fks = {
                fk["name"]: fk["options"] for fk in insp.get_foreign_keys("note_tags")
            }
            assert fks["note_tags_note_id_fkey"].get("ondelete") == "CASCADE"
        finally:
            trans.rollback()
    engine.dispose()
