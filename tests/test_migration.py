import pytest
from sqlalchemy import create_engine, inspect, select, event

from app.board import Listing, Sync, Base as Board
from app.db.models import Base, SettingsModel
from scripts.migrate_database import migrate


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / "test snapshot.sqlite"
    engine = create_engine("sqlite:///" + path.as_posix())
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        Board.metadata.create_all(conn)
        conn.exec_driver_sql("CREATE VIRTUAL TABLE jobs_fts USING fts5(title)")
        conn.execute(SettingsModel.__table__.insert(), {"key":"pilot", "value":{"enabled":False}})
        conn.execute(Sync.__table__.insert(), {"source":"pintern", "message":"ready"})
        conn.execute(Listing.__table__.insert(), {"id":42, "url":"https://example.org", "status":"interview"})
    engine.dispose()
    return path


def test_rehearse_then_copy(snapshot):
    target = create_engine("sqlite://")
    rehearsal = migrate(snapshot, target)
    assert not inspect(target).get_table_names()
    assert rehearsal["settings"] == rehearsal["discovery_health"] == rehearsal["discovery_listings"] == 1
    assert rehearsal["sends"] == 0
    assert migrate(snapshot, target, apply=True) == rehearsal
    with target.connect() as conn:
        assert conn.scalar(select(SettingsModel.value)) == {"enabled":False}
        assert conn.scalar(select(Listing.status).where(Listing.id == 42)) == "interview"
    with pytest.raises(ValueError, match="must be empty"):
        migrate(snapshot, target, apply=True)


def test_late_failure_rolls_back(snapshot):
    target = create_engine("sqlite://")

    @event.listens_for(target, "before_cursor_execute")
    def fail(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO discovery_listings"):
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        migrate(snapshot, target, apply=True)
    assert not inspect(target).get_table_names()
