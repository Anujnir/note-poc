from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure the app's global engine also targets the test database, never a .env dev database.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ.setdefault("JWT_SECRET", "test-secret")

from app.core.deps import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import Note, Tag, User


@pytest.fixture()
def test_env() -> Iterator[tuple[TestClient, sessionmaker[Session], User, User]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(
        engine,
        "connect",
        lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False)
    user_ids: list[int] = []
    try:
        with TestSession() as db:
            suffix = uuid4().hex
            user_a = User(
                email=f"a-{suffix}@example.com",
                name="User A",
                hashed_password="hash",
                is_active=True,
            )
            user_b = User(
                email=f"b-{suffix}@example.com",
                name="User B",
                hashed_password="hash",
                is_active=True,
            )
            db.add_all([user_a, user_b])
            db.commit()
            db.refresh(user_a)
            db.refresh(user_b)
            user_ids = [user_a.id, user_b.id]

        def override_db() -> Iterator[Session]:
            session = TestSession()
            try:
                yield session
            finally:
                session.close()

        def override_user() -> User:
            with TestSession() as session:
                return session.get(User, user_a.id)

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = override_user

        with TestClient(app) as client:
            yield client, TestSession, user_a, user_b
    finally:
        app.dependency_overrides.clear()
        if user_ids:
            with TestSession() as cleanup_db:
                cleanup_db.execute(delete(User).where(User.id.in_(user_ids)))
                cleanup_db.commit()
        Base.metadata.drop_all(engine)
        engine.dispose()


def create_note(
    TestSession: sessionmaker[Session], user: User, title: str = "Title"
) -> Note:
    with TestSession() as db:
        note = Note(title=title, content="Content", user_id=user.id)
        db.add(note)
        db.commit()
        db.refresh(note)
        return note


def set_current_user(
    app: FastAPI, TestSession: sessionmaker[Session], user: User
) -> None:
    def override_user() -> User:
        with TestSession() as db:
            return db.get(User, user.id)

    app.dependency_overrides[get_current_user] = override_user


def test_delete_hides_note_and_adds_to_trash(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    note = create_note(TestSession, user_a)

    assert client.delete(f"/notes/{note.id}").status_code == 204
    assert client.get("/notes").json() == []
    assert client.get(f"/notes/{note.id}").status_code == 404

    response = client.get("/notes/trash")
    assert response.status_code == 200
    assert response.json()[0]["id"] == note.id
    assert response.json()[0]["deleted_at"] is not None


def test_soft_deleted_note_remains_in_database(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    note = create_note(TestSession, user_a)

    assert client.delete(f"/notes/{note.id}").status_code == 204
    with TestSession() as db:
        stored_note = db.get(Note, note.id)
        assert stored_note is not None
        assert stored_note.deleted_at is not None


def test_trash_is_ordered_by_deletion_time_newest_first(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    notes = [
        create_note(TestSession, user_a, title)
        for title in ("Oldest", "Newest", "Middle")
    ]
    for note in notes:
        assert client.delete(f"/notes/{note.id}").status_code == 204

    base = datetime.now(timezone.utc).replace(tzinfo=None)
    deletion_times = (base - timedelta(minutes=30), base, base - timedelta(minutes=10))
    with TestSession() as db:
        for note, deleted_at in zip(notes, deletion_times, strict=True):
            db.get(Note, note.id).deleted_at = deleted_at
        db.commit()

    response = client.get("/notes/trash")
    assert [item["id"] for item in response.json()] == [
        notes[1].id,
        notes[2].id,
        notes[0].id,
    ]


def test_restore_and_restore_active_conflict(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    note = create_note(TestSession, user_a)
    assert client.delete(f"/notes/{note.id}").status_code == 204
    assert client.post(f"/notes/{note.id}/restore").status_code == 200
    assert client.get(f"/notes/{note.id}").status_code == 200

    assert client.post(f"/notes/{note.id}/restore").status_code == 409


def test_deleted_note_cannot_be_updated(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    note = create_note(TestSession, user_a)
    assert client.delete(f"/notes/{note.id}").status_code == 204
    assert client.patch(f"/notes/{note.id}", json={"title": "Changed"}).status_code == 404


def test_permanent_delete_active_conflict_and_trashed_removal(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    active = create_note(TestSession, user_a, "Active")
    trashed = create_note(TestSession, user_a, "Trashed")

    assert client.delete(f"/notes/{active.id}/permanent").status_code == 409
    assert client.delete(f"/notes/{trashed.id}").status_code == 204
    assert client.delete(f"/notes/{trashed.id}/permanent").status_code == 204
    assert client.get("/notes/trash").json() == []
    with TestSession() as db:
        assert db.get(Note, trashed.id) is None


def test_user_b_cannot_access_user_a_trashed_note(test_env) -> None:
    client, TestSession, user_a, user_b = test_env
    note = create_note(TestSession, user_a)
    assert client.delete(f"/notes/{note.id}").status_code == 204

    set_current_user(app, TestSession, user_b)
    assert client.get(f"/notes/{note.id}").status_code == 404
    assert client.post(f"/notes/{note.id}/restore").status_code == 404
    assert client.delete(f"/notes/{note.id}/permanent").status_code == 404
    assert client.get("/notes/trash").json() == []


def test_delete_already_deleted_returns_404(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    note = create_note(TestSession, user_a)
    assert client.delete(f"/notes/{note.id}").status_code == 204
    assert client.delete(f"/notes/{note.id}").status_code == 404


def test_empty_trash_leaves_active_notes(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    active = create_note(TestSession, user_a, "Active")
    trashed = create_note(TestSession, user_a, "Trashed")
    assert client.delete(f"/notes/{trashed.id}").status_code == 204

    assert client.delete("/notes/trash").status_code == 204
    assert client.get("/notes/trash").json() == []
    assert client.get(f"/notes/{active.id}").status_code == 200


def test_empty_trash_does_not_remove_another_users_notes(test_env) -> None:
    client, TestSession, user_a, user_b = test_env
    note_a = create_note(TestSession, user_a, "User A trash")
    note_b = create_note(TestSession, user_b, "User B trash")
    assert client.delete(f"/notes/{note_a.id}").status_code == 204

    set_current_user(app, TestSession, user_b)
    assert client.delete(f"/notes/{note_b.id}").status_code == 204
    assert client.delete("/notes/trash").status_code == 204

    set_current_user(app, TestSession, user_a)
    assert [item["id"] for item in client.get("/notes/trash").json()] == [note_a.id]
    with TestSession() as db:
        assert db.get(Note, note_a.id) is not None
        assert db.get(Note, note_b.id) is None


def test_permanent_delete_removes_tag_association(test_env) -> None:
    client, TestSession, user_a, _ = test_env
    note = create_note(TestSession, user_a)
    with TestSession() as db:
        stored_note = db.get(Note, note.id)
        tag = Tag(name="work", user_id=user_a.id)
        tag.notes.append(stored_note)
        db.add(tag)
        db.commit()
        tag_id = tag.id

    assert client.delete(f"/notes/{note.id}").status_code == 204
    assert client.delete(f"/notes/{note.id}/permanent").status_code == 204

    with TestSession() as db:
        tag = db.get(Tag, tag_id)
        assert tag is not None
        assert tag.notes == []


def test_trash_endpoints_require_authentication() -> None:
    with TestClient(app) as client:
        assert client.get("/notes/trash").status_code == 401
        assert client.post("/notes/1/restore").status_code == 401
        assert client.delete("/notes/1/permanent").status_code == 401
