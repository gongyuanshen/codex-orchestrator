"""HTTP history and export must follow one run's ordered, non-contiguous sequence."""
import asyncio
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.testclient import TestClient

from orchestrator.config import Settings
from orchestrator.daemon import create_app
from orchestrator.rpc_handlers import EventBus


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    app = create_app(Settings(data_dir=tmp_path / "data"), start_watchdog=False, start_gc=False)
    with TestClient(app) as client:
        db = app.state.db
        rid, other = [db.create_run(project_root=tmp_path, mode="swarm", title=t, is_git=False)["id"]
                      for t in ("board", "unrelated")]
        app.state.board.worker_register(rid, "reader", role="coder", status="working")
        yield client, db, rid, other


def _seed(db, rid, other, count):
    def rows():
        for n in range(count):
            if n % 17 == 0:
                yield other, "main", "foreign", "not part of the export"
            yield rid, "team" if n % 3 else "main", f"item-{n}", f"{n:06d}:" + "z" * 121

    with db.transaction() as conn:
        conn.executemany(
            """INSERT INTO board_messages(run_id, channel, summary, body_md, sender, mentions_json, created_at)
               VALUES (?, ?, ?, ?, 'sender', '["reader"]', 1700000000)""", rows())
    return [r[0] for r in db.connect().execute("SELECT seq FROM board_messages WHERE run_id=? ORDER BY seq", (rid,))]


@pytest.mark.parametrize("count", [0, 100, 10000, 10001, 12500, 100000])
def test_latest_snapshot_and_entire_export(history, count):
    client, db, rid, other = history
    seqs = _seed(db, rid, other, count)
    if seqs:
        db.set_read_cursor(rid, "reader", "team", seqs[5])
    cursors = db.list_read_cursors(rid)
    base = f"/api/runs/{rid}"
    response = client.get(base + "/snapshot")
    assert response.status_code == 200 and len(response.content) <= 256 * 1024
    snapshot = response.json()
    assert [m["seq"] for m in snapshot["messages"]] == seqs[-100:]
    assert snapshot["latest_seq"] == (seqs[-1] if seqs else 0)
    assert snapshot["message_count"] == count
    assert snapshot["message_page"]["has_more"] is (count > 100)
    span = {"first_seq": seqs[0] if count else None, "last_seq": seqs[-1] if count else None, "count": count}
    exported = client.get(base + "/export?format=json").json()
    assert exported["message_range"] == span and len(exported["messages"]) == count
    for start in range(0, count, 1000):
        actual = db.query_board_messages(rid, since_seq=seqs[start - 1] if start else 0, limit=1000)
        assert exported["messages"][start:start + 1000] == actual
    del exported
    md = client.get(base + "/export?format=md").text
    assert f"共 {count} 条" in md and "foreign" not in md
    assert [int(seq) for seq in re.findall(r"^### #(\d+) ", md, re.M)] == seqs
    assert [int(n) for n in re.findall(r"^(\d{6}):z{121}$", md, re.M)] == list(range(count))
    assert db.list_read_cursors(rid) == cursors


def test_exclusive_history_and_catchup_preserve_gaps_and_upper_bound(history):
    client, db, rid, other = history
    seqs = _seed(db, rid, other, 303)
    base = f"/api/runs/{rid}"
    snap = client.get(base + "/snapshot").json()
    page = client.get(base + f"/messages?before_seq={snap['messages'][0]['seq']}").json()
    assert [m["seq"] for m in page["messages"]] == seqs[-200:-100]
    assert page["message_page"]["has_more"] is True
    earlier = client.get(base + f"/messages?before_seq={seqs[100]}").json()
    assert [m["seq"] for m in earlier["messages"]] == seqs[:100]
    assert earlier["message_page"]["has_more"] is False
    page = client.get(base + f"/snapshot?since_seq={seqs[2]}").json()
    upper = page["latest_seq"]
    _seed(db, rid, other, 5)
    received = []
    while True:
        received.extend(m["seq"] for m in page["messages"])
        if not page["message_page"]["has_more"]:
            break
        assert page["messages"] and len(received) < len(seqs)
        page = client.get(base + f"/messages?since_seq={received[-1]}&through_seq={upper}").json()
    assert received == seqs[3:]
    assert db.list_read_cursors(rid) == {}
    for query in ("", "before_seq=1&since_seq=0", "since_seq=-1", "before_seq=bogus",
                  "before_seq=2&through_seq=1", "since_seq=0&through_seq=99999999999999999999"):
        assert client.get(base + "/messages?" + query).status_code == 400, query
    assert client.get("/api/runs/missing/messages?since_seq=0").status_code == 404


def test_mention_and_total_use_the_same_cursor_during_a_concurrent_read(history, monkeypatch):
    client, db, rid, other = history
    seqs = _seed(db, rid, other, 4)
    read = db.list_read_cursors

    def advance_after_read(run):
        cursors = read(run)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(db.set_read_cursor, run, "reader", "__all__", seqs[-1]).result(timeout=3)
        return cursors

    with monkeypatch.context() as mp:
        mp.setattr(db, "list_read_cursors", advance_after_read)
        unread = client.app.state.board.board_status(rid)["unread_by_worker"]["reader"]
    assert unread["mentions"] == unread["total"] == 4
    after = client.app.state.board.board_status(rid)["unread_by_worker"]["reader"]
    assert after["mentions"] == after["total"] == 0


def test_unread_across_all_and_per_channel_cursors_uses_real_sequences(history):
    client, db, rid, other = history
    seqs = _seed(db, rid, other, 347)
    board = client.app.state.board
    board.worker_register(rid, "second", role="coder", status="working")
    db.set_read_cursor(rid, "reader", "__all__", seqs[117])
    db.set_read_cursor(rid, "reader", "team", seqs[220])
    db.set_read_cursor(rid, "second", "main", seqs[-1])
    db.set_read_cursor(rid, "coordinator", "__all__", seqs[222])
    with db.transaction() as conn:
        conn.execute("""UPDATE board_messages SET mentions_json='["second","second","coordinator"]'
                        WHERE run_id=? AND seq%7=0""", (rid,))
    raw = db.query_board_messages(rid, limit=None)
    cursors = db.list_read_cursors(rid)
    for compact in (False, True):
        summary = board.board_status(rid, compact=compact)
        assert summary["latest_seq"] == seqs[-1]
        for name in ("reader", "second", "coordinator"):
            unread = [m for m in raw if m["seq"] > max(cursors.get((name, "__all__"), 0),
                                                       cursors.get((name, m["channel"]), 0))]
            by_channel = {ch: sum(m["channel"] == ch for m in unread) for ch in ("main", "team")}
            if name == "coordinator":
                assert summary["unread_by_channel"] == by_channel
            else:
                assert summary["unread_by_worker"][name] == {
                    "mentions": sum(name in m["mentions"] for m in unread),
                    "total": len(unread), "by_channel": by_channel,
                }
    assert db.list_read_cursors(rid) == cursors


@pytest.mark.parametrize("fmt", ["md", "json"])
@pytest.mark.parametrize("truncate", [False, True])
def test_export_freezes_bound_and_never_serves_partial_success(history, monkeypatch, fmt, truncate):
    client, db, rid, other = history
    seqs = _seed(db, rid, other, 2301)
    original = db.query_board_messages
    calls = 0

    def concurrent(*args, **kw):
        nonlocal calls
        calls += 1
        assert kw["through_seq"] == seqs[-1] and 0 < kw["limit"] <= 1000
        if calls == 1:
            _seed(db, rid, other, 1)
        if truncate and calls == 2:
            return []
        return original(*args, **kw)

    monkeypatch.setattr(db, "query_board_messages", concurrent)
    response = client.get(f"/api/runs/{rid}/export?format={fmt}")
    assert calls >= 2
    if truncate:
        assert response.status_code == 500 and "incomplete" in response.text.lower()
        assert "content-disposition" not in response.headers
    else:
        assert response.status_code == 200 and int(response.headers["content-length"]) == len(response.content)
        actual = ([m["seq"] for m in response.json()["messages"]] if fmt == "json" else
                  [int(v) for v in re.findall(r"^### #(\d+) ", response.text, re.M)])
        assert actual == seqs


def test_overflow_only_marks_the_subscriber_that_lost_events():
    async def slow_and_fast():
        bus = EventBus()
        _, slow = bus.subscribe("r")
        _, fast = bus.subscribe("r")
        for seq in range(1, 301):
            bus.publish("board_message", {"run_id": "r", "seq": seq})
            assert not fast.get_nowait()["data"].get("resync_required")
        kept = [slow.get_nowait()["data"] for _ in range(slow.qsize())]
        assert [m["seq"] for m in kept] == list(range(45, 301))
        assert kept[-1]["resync_required"] is True

    asyncio.run(slow_and_fast())
