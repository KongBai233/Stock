# -*- coding: utf-8 -*-
"""Unit tests for P2-2: SSE task stream subscribe-before-snapshot race fix
and bounded subscriber queue backpressure."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from api.v1.endpoints.analysis import task_stream
from src.services.task_queue import (
    AnalysisTaskQueue,
    SSE_SUBSCRIBER_QUEUE_MAXSIZE,
    TaskInfo,
    TaskStatus,
)


def _parse_sse_chunk(chunk: str) -> tuple[str, dict]:
    event_type = ""
    data_str = ""
    for line in chunk.strip().splitlines():
        if line.startswith("event:"):
            event_type = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_str = line.split(":", 1)[1].strip()
    return event_type, json.loads(data_str)


def _make_task(task_id: str, stock_code: str = "600030") -> TaskInfo:
    return TaskInfo(
        task_id=task_id,
        stock_code=stock_code,
        status=TaskStatus.PENDING,
    )


def _new_isolated_queue() -> AnalysisTaskQueue:
    """Create an isolated AnalysisTaskQueue instance without mutating the global singleton."""
    queue = object.__new__(AnalysisTaskQueue)
    AnalysisTaskQueue.__init__(queue, max_workers=1)
    return queue


@pytest.mark.asyncio
async def test_sse_subscribes_before_snapshot_captures_window_events_and_dedups_created():
    tq = _new_isolated_queue()
    task = _make_task("task-win-1", "600030")
    events_log: list[str] = []
    original_subscribe = tq.subscribe

    def tracked_subscribe(q):
        events_log.append(f"subscribe:maxsize={q.maxsize}")
        original_subscribe(q)

    def snapshot_with_window_race():
        events_log.append("snapshot")
        # Simulate concurrent state transitions arriving right during snapshot window:
        # duplicate task_created + state progression events
        tq._broadcast_event("task_created", task.to_dict())
        started_data = {**task.to_dict(), "status": "processing", "progress": 10}
        tq._broadcast_event("task_started", started_data)
        progress_data = {**task.to_dict(), "status": "processing", "progress": 50}
        tq._broadcast_event("task_progress", progress_data)
        done_data = {**task.to_dict(), "status": "completed", "progress": 100}
        tq._broadcast_event("task_completed", done_data)
        return [task]

    with patch("api.v1.endpoints.analysis.get_task_queue", return_value=tq),             patch.object(tq, "subscribe", side_effect=tracked_subscribe),             patch.object(tq, "list_pending_tasks", side_effect=snapshot_with_window_race):
        response = await task_stream()
        gen = response.body_iterator
        received = []
        try:
            for _ in range(5):
                chunk = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
                received.append(_parse_sse_chunk(chunk))
        finally:
            await gen.aclose()

    # Subscribe must occur BEFORE snapshot and use bounded maxsize
    assert events_log == [f"subscribe:maxsize={SSE_SUBSCRIBER_QUEUE_MAXSIZE}", "snapshot"]

    # Connected -> snapshot task_created (deduped) -> started -> progress -> completed
    event_types = [evt for evt, _ in received]
    assert event_types == [
        "connected",
        "task_created",
        "task_started",
        "task_progress",
        "task_completed",
    ]
    assert received[1][1]["task_id"] == "task-win-1"
    assert received[2][1]["status"] == "processing"
    assert received[4][1]["status"] == "completed"

    # Unsubscribed cleanly on close
    assert len(tq._subscribers) == 0


@pytest.mark.asyncio
async def test_broadcast_backpressure_drops_oldest_and_keeps_latest_without_error():
    tq = _new_isolated_queue()
    bounded_q: asyncio.Queue = asyncio.Queue(maxsize=3)
    tq.subscribe(bounded_q)

    # Broadcast 5 events from a worker thread to exercise call_soon_threadsafe path
    done = threading.Event()
    worker_errors: list[Exception] = []

    def producer():
        try:
            for idx in range(1, 6):
                tq._broadcast_event("task_progress", {"task_id": "t1", "seq": idx})
        except Exception as exc:  # pragma: no cover
            worker_errors.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=producer)
    thread.start()
    done.wait(timeout=2.0)
    thread.join(timeout=2.0)

    # Allow scheduled call_soon_threadsafe callbacks to run on the event loop
    await asyncio.sleep(0.05)

    assert worker_errors == []
    assert bounded_q.qsize() == 3
    seqs = [bounded_q.get_nowait()["data"]["seq"] for _ in range(3)]
    assert seqs == [3, 4, 5]
    assert tq.dropped_event_count == 2

    tq.unsubscribe(bounded_q)
    assert len(tq._subscribers) == 0


@pytest.mark.asyncio
async def test_sse_unsubscribes_on_early_disconnect_and_snapshot_exception():
    tq = _new_isolated_queue()

    # Case 1: Client disconnects right after receiving 'connected' (before snapshot finishes)
    with patch("api.v1.endpoints.analysis.get_task_queue", return_value=tq),             patch.object(tq, "list_pending_tasks", return_value=[_make_task("t-early")]):
        response = await task_stream()
        gen = response.body_iterator
        first_chunk = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        evt_type, _ = _parse_sse_chunk(first_chunk)
        assert evt_type == "connected"
        assert len(tq._subscribers) == 1
        await gen.aclose()
        assert len(tq._subscribers) == 0

    # Case 2: Exception raised during snapshot retrieval still runs finally -> unsubscribe
    with patch("api.v1.endpoints.analysis.get_task_queue", return_value=tq),             patch.object(tq, "list_pending_tasks", side_effect=RuntimeError("snapshot boom")):
        response = await task_stream()
        gen = response.body_iterator
        first_chunk = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert _parse_sse_chunk(first_chunk)[0] == "connected"
        assert len(tq._subscribers) == 1
        with pytest.raises(RuntimeError, match="snapshot boom"):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert len(tq._subscribers) == 0
