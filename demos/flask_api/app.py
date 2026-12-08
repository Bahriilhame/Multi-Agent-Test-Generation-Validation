"""Flask API demo with a real service/repository/SQLite integration path."""

from __future__ import annotations

from flask import Flask, g, jsonify, request

from database import connect, initialize
from repository import TaskRepository
from service import TaskService, ValidationError


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(DATABASE=str(app.instance_path + "/tasks.sqlite3"))
    if test_config:
        app.config.update(test_config)

    def repository() -> TaskRepository:
        if "task_repository" not in g:
            if not app.extensions.get("tasks_schema_ready"):
                initialize(app.config["DATABASE"])
                app.extensions["tasks_schema_ready"] = True
            g.task_repository = TaskRepository(connect(app.config["DATABASE"]))
        return g.task_repository

    @app.teardown_appcontext
    def close_connection(_error: BaseException | None) -> None:
        current = g.pop("task_repository", None)
        if current is not None:
            current.close()

    tasks = TaskService(repository)

    @app.post("/tasks")
    def create_task():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error="A JSON object is required"), 400
        try:
            created = tasks.create(payload.get("title"))
        except ValidationError as error:
            return jsonify(error=str(error)), 400
        return jsonify(created), 201

    @app.get("/tasks")
    def list_tasks():
        return jsonify(tasks.list_all())

    return app


app = create_app()
