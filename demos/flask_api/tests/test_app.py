import sqlite3

import pytest

from app import create_app
from service import TaskService, ValidationError


@pytest.fixture
def app(tmp_path):
    application = create_app({"TESTING": True, "DATABASE": tmp_path / "tasks.sqlite3"})
    yield application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.mark.smarttest_unit
def test_service_trims_task_title_before_persistence():
    class Repository:
        def create(self, title):
            return {"id": 7, "title": title}

    service = TaskService(lambda: Repository())
    assert service.create("  prepare demo  ") == {"id": 7, "title": "prepare demo"}


@pytest.mark.smarttest_unit
@pytest.mark.parametrize("title", [None, "", "   ", 12])
def test_service_rejects_invalid_titles(title):
    service = TaskService(lambda: None)
    with pytest.raises(ValidationError):
        service.create(title)


@pytest.mark.smarttest_integration
def test_post_then_get_traverses_route_service_repository_and_sqlite(client, app):
    created = client.post("/tasks", json={"title": "  prepare defense  "})
    listed = client.get("/tasks")

    assert created.status_code == 201
    assert created.json == {"id": 1, "title": "prepare defense"}
    assert listed.status_code == 200
    assert listed.json == [{"id": 1, "title": "prepare defense"}]

    with sqlite3.connect(app.config["DATABASE"]) as connection:
        persisted = connection.execute("SELECT id, title FROM tasks").fetchall()
    assert persisted == [(1, "prepare defense")]


@pytest.mark.smarttest_integration
@pytest.mark.parametrize("payload", [{}, {"title": "  "}, {"title": 8}, None])
def test_post_rejects_invalid_payload_without_persisting(client, app, payload):
    response = client.post("/tasks", json=payload) if payload is not None else client.post("/tasks", data="not-json")

    assert response.status_code == 400
    assert "error" in response.json
    if app.config["DATABASE"].exists():
        with sqlite3.connect(app.config["DATABASE"]) as connection:
            assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
