from app import TaskService

from app import ValidationError

import pytest

from database import sqlite3

@pytest.mark.smarttest_integration
def test_post_empty_title_rejects_and_does_not_persist(tmp_path):
    from app import create_app
    import sqlite3

    database = tmp_path / "test.db"

    app = create_app({
        "TESTING": True,
        "DATABASE": database
    })

    with app.test_client() as client:
        response = client.post("/tasks", json={"title": ""})

        assert response.status_code == 400
        assert "error" in response.get_json()

    if database.exists():
        with sqlite3.connect(database) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM tasks"
            ).fetchone()[0]

            assert count == 0, "Empty task must not be persisted"
