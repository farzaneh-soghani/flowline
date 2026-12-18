"""Gemeinsame Pytest-Fixtures. SQLite erzwingen, bevor app.py DATABASE_URL lädt."""

import os

os.environ["DATABASE_URL"] = "sqlite://"

import pytest
from app import app as flask_app, db


@pytest.fixture
def app_instance():
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app_instance):
    return app_instance.test_client()
