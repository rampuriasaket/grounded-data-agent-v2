"""What used to live in files now lives in the database or the environment: the connection key and the model's conversation memory."""
import time

import pytest
from cryptography.fernet import Fernet

from app import agents, connections, db
from app.config import META_DB


def test_the_connection_key_comes_from_the_environment_and_no_file_is_written(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("GDA_SECRET_KEY", key)
    monkeypatch.setattr(connections, "KEY_FILE", connections.KEY_FILE.with_name(".never_written"))
    token = connections._fernet().encrypt(b"s3cret")
    assert Fernet(key.encode()).decrypt(token) == b"s3cret" and not connections.KEY_FILE.exists()


def test_a_bad_key_in_the_environment_is_a_clear_error(monkeypatch):
    monkeypatch.setenv("GDA_SECRET_KEY", "not-a-key")
    with pytest.raises(RuntimeError, match="GDA_SECRET_KEY"):
        connections._fernet()


def test_without_an_environment_key_a_key_file_is_generated_and_reused(monkeypatch, tmp_path):
    monkeypatch.delenv("GDA_SECRET_KEY", raising=False)
    monkeypatch.setattr(connections, "PLATFORM_DIR", tmp_path)
    monkeypatch.setattr(connections, "KEY_FILE", tmp_path / ".secret_key")
    token = connections._fernet().encrypt(b"x")
    assert connections.KEY_FILE.exists() and connections._fernet().decrypt(token) == b"x"


def test_conversation_memory_is_in_the_app_database_and_old_chats_can_be_forgotten():
    cp = agents.checkpointer()
    now = time.time()
    with db.tx() as c:
        for sid, age in (("old-chat", 40), ("new-chat", 1)):
            c.execute("INSERT INTO chat_sessions(id, agent_id, title, created_at, updated_at) VALUES(?,?,?,?,?)", (sid, "thanksgiving_sales", sid, now - age * 86400, now - age * 86400))
    for sid in ("old-chat", "new-chat"):
        cp.conn.execute("INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, type, checkpoint, metadata) VALUES(?,?,?,?,?,?)", (sid, "", "1", "json", b"{}", b"{}"))
        cp.conn.execute("INSERT INTO writes(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value) VALUES(?,?,?,?,?,?,?,?)", (sid, "", "1", "t", 0, "c", "json", b"{}"))
    cp.conn.commit()
    assert META_DB.exists() and agents.prune_memory() == 0                                    # nothing is forgotten until a retention is set
    db.meta_set("chat_retention_days", "30")
    assert agents.prune_memory() == 1
    left = {r[0] for r in cp.conn.execute("SELECT thread_id FROM checkpoints")} | {r[0] for r in cp.conn.execute("SELECT thread_id FROM writes")}
    assert left == {"new-chat"}
    with db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM chat_sessions WHERE id='old-chat'").fetchone()[0] == 1       # the chat history shown in the UI stays
