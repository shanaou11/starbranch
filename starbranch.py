"""Read-only, loopback Starbranch viewer. Run with python -B starbranch.py."""

import argparse
from bisect import bisect_left, bisect_right
from collections import OrderedDict, defaultdict, deque
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import socket
import sqlite3
import stat
import threading
import time
from typing import NamedTuple
import unicodedata


HOST = "127.0.0.1"
DEFAULT_PORT = 8765
SEED_LIMIT = 96
CHAT_LIMIT = 13
NODE_LIMIT = 64
DEPTH_LIMIT = 32
FRESH_SECONDS = 90
ITEM_LIMIT = 32
CACHE_SECONDS = 2
MESSAGE_WINDOW_SECONDS = 120
MESSAGE_SOURCE_LIMIT = 96
MESSAGE_TAIL_BYTES = 256 * 1024
MESSAGE_LIMIT = 128
MESSAGE_FAMILY_LIMIT = 256
CROSS_CHAT_WINDOW_MS = 24 * 60 * 60 * 1000
CROSS_CHAT_PAIR_MS = 5 * 60 * 1000
CROSS_CHAT_CLOCK_MARGIN_MS = 1000
CROSS_CHAT_PAGE_LIMIT = 1024
CROSS_CHAT_ITEM_BYTES = 64 * 1024
CROSS_CHAT_REFRESH_MS = 30 * 1000
CROSS_CHAT_RETAIN_LIMIT = 4096
CROSS_CHAT_LIMIT = 128
RECENT_TURN_LIMIT = 5
SLEEP_SCAN_BYTES = 256 * 1024
SLEEP_CACHE_LIMIT = CHAT_LIMIT * NODE_LIMIT
MAX_SLEEP_MS = 43_200_000
RESUME_HEADER_BYTES = 64 * 1024
RESUME_SCAN_BYTES = 512 * 1024
RESUME_PENDING_LIMIT = ITEM_LIMIT
INDEX = Path(__file__).with_name("index.html")

# This predicate matches Codex's partial index for interactive chats. SQLite
# can walk that index without fetching the underlying preview text.
INTERACTIVE_SOURCES = """('cli','vscode','{"custom":"atlas"}','{"custom":"chatgpt"}')"""
ROOT_CLASS = f"""(
    thread_source IN ('user', 'chatgpt_handoff', 'agent_created_thread')
    OR ((thread_source IS NULL OR thread_source = '') AND source IN {INTERACTIVE_SOURCES})
)"""
INTERACTIVE_SEEDS_SQL = f"""
    SELECT id, updated_at_ms FROM threads
    WHERE archived = 0 AND preview <> '' AND attached_thread_parent_id IS NULL
          AND source IN {INTERACTIVE_SOURCES} AND {ROOT_CLASS}
    ORDER BY updated_at_ms DESC, id DESC LIMIT ?
"""
ROOT_SQL = f"SELECT 1 FROM threads WHERE id = ? AND archived = 0 AND {ROOT_CLASS}"
THREAD_SQL = """
    SELECT t.id, t.archived, t.name, t.agent_nickname, t.model,
           t.reasoning_effort, t.cwd, t.project_id, p.name AS project_name
    FROM threads AS t LEFT JOIN projects AS p ON p.id = t.project_id
    WHERE t.id = ?
"""
AGENT_INVENTORY_SQL = """
    WITH RECURSIVE family(id) AS (
        SELECT :root
        UNION
        SELECT edge.child_thread_id
        FROM family JOIN thread_spawn_edges AS edge ON edge.parent_thread_id = family.id
    )
    SELECT thread.model, thread.reasoning_effort, count(*) AS total,
           sum(edge.parent_thread_id = :root) AS direct,
           sum(edge.parent_thread_id <> :root AND parent.child_thread_id IS NOT NULL) AS grandchildren
    FROM family
    JOIN thread_spawn_edges AS edge ON edge.child_thread_id = family.id
    LEFT JOIN thread_spawn_edges AS parent
      ON parent.child_thread_id = edge.parent_thread_id AND parent.parent_thread_id = :root
    LEFT JOIN threads AS thread ON thread.id = family.id
    WHERE family.id <> :root
    GROUP BY thread.model, thread.reasoning_effort
    ORDER BY thread.model, thread.reasoning_effort
"""
TURN_FIELDS = "turn_id, status, started_at, completed_at"
TURNS_SQL = """
    SELECT {fields} FROM thread_turns
    WHERE thread_id = ? ORDER BY rollout_ordinal DESC LIMIT ?
"""
TURN_SQL = TURNS_SQL.format(fields=TURN_FIELDS)
TURN_SOURCE_SQL = TURNS_SQL.format(fields=TURN_FIELDS + ", rollout_ordinal, rollout_byte_offset")
ITEM_ACTIVITY_SQL = """
    SELECT max(coalesce(completed_at_ms, started_at_ms)) FROM (
        SELECT item_type, started_at_ms, completed_at_ms
        FROM thread_items INDEXED BY idx_thread_items_by_turn_updated_page
        WHERE thread_id = :thread AND turn_id = :turn
        ORDER BY updated_at_ordinal DESC LIMIT :limit
    )
    WHERE item_type IN ('agentMessage', 'reasoning', 'commandExecution', 'mcpToolCall',
                        'collabAgentToolCall', 'fileChange', 'webSearch', 'imageView')
      AND (started_at_ms IS NULL OR (typeof(started_at_ms) = 'integer'
           AND started_at_ms BETWEEN :turn_start AND :now))
      AND (completed_at_ms IS NULL OR (typeof(completed_at_ms) = 'integer'
           AND completed_at_ms BETWEEN coalesce(started_at_ms, :turn_start) AND :now))
"""
SLEEP_ACTIVITY_SQL = """
    WITH recent AS MATERIALIZED (
        SELECT rowid, item_type, started_at_ms, completed_at_ms, rollout_ordinal, updated_at_ordinal
        FROM thread_items INDEXED BY idx_thread_items_by_turn_updated_page
        WHERE thread_id = :thread AND turn_id = :turn
        ORDER BY updated_at_ordinal DESC LIMIT :limit
    ), activity AS (
        SELECT max(coalesce(completed_at_ms, started_at_ms)) AS stamp,
               max(updated_at_ordinal) AS latest_ordinal FROM recent
        WHERE item_type IN ('agentMessage', 'reasoning', 'commandExecution', 'mcpToolCall',
                            'collabAgentToolCall', 'fileChange', 'webSearch', 'imageView')
          AND (started_at_ms IS NULL OR (typeof(started_at_ms) = 'integer'
               AND started_at_ms BETWEEN :turn_start AND :now))
          AND (completed_at_ms IS NULL OR (typeof(completed_at_ms) = 'integer'
               AND completed_at_ms BETWEEN coalesce(started_at_ms, :turn_start) AND :now))
          AND coalesce(completed_at_ms, started_at_ms) IS NOT NULL
    ), sleep AS (
        SELECT rowid, started_at_ms, completed_at_ms FROM recent
        WHERE item_type = 'sleep' ORDER BY rollout_ordinal DESC LIMIT 1
    )
    SELECT activity.stamp, activity.latest_ordinal, sleep.started_at_ms, sleep.completed_at_ms,
           items.item_id,
           CASE WHEN length(CAST(items.item_json AS BLOB)) <= 512 THEN items.item_json END
    FROM (SELECT 1) LEFT JOIN activity ON TRUE LEFT JOIN sleep ON TRUE
    LEFT JOIN thread_items AS items ON items.rowid = sleep.rowid
"""
MESSAGE_FAMILY_SQL = """
    SELECT e.child_thread_id AS id, t.agent_path
    FROM thread_spawn_edges AS e LEFT JOIN threads AS t ON t.id = e.child_thread_id
    WHERE e.parent_thread_id = ? LIMIT ?
"""
PARENT_ASSIGNMENT_SQL = """
    SELECT child.rollout_path, child.agent_path, parent.agent_path AS author,
           edge.parent_thread_id AS grandparent
    FROM thread_spawn_edges AS relation
    JOIN threads AS child ON child.id = relation.child_thread_id
    JOIN threads AS parent ON parent.id = relation.parent_thread_id
    LEFT JOIN thread_spawn_edges AS edge ON edge.child_thread_id = parent.id
    WHERE child.id = ? AND parent.id = ?
"""
CROSS_CHAT_VERSION_SQL = """
    SELECT (SELECT rollout_ordinal FROM thread_items INDEXED BY idx_thread_items_page
            WHERE thread_id = :thread ORDER BY rollout_ordinal DESC LIMIT 1),
           (SELECT updated_at_ordinal FROM thread_items INDEXED BY idx_thread_items_updated_page
            WHERE thread_id = :thread ORDER BY updated_at_ordinal DESC LIMIT 1)
"""
CROSS_CHAT_PAGE_SQL = """
    SELECT items.item_id, page.created_at_ms, page.item_type, items.item_json
    FROM (
        SELECT rowid AS record, created_at_ms, item_type
        FROM thread_items INDEXED BY idx_thread_items_page
        WHERE thread_id = :thread ORDER BY rollout_ordinal DESC LIMIT :limit
    ) AS page
    CROSS JOIN thread_items AS items ON items.rowid = page.record
    WHERE page.created_at_ms >= :cutoff AND page.item_type IN ('mcpToolCall', 'functionCallOutput')
      AND instr(substr(items.item_json, 1, 512), '"send_message_to_thread"') > 0
      AND length(CAST(items.item_json AS BLOB)) <= :item_bytes
"""
THREAD_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
SPLIT_ROLLOUT = re.compile(
    r"rollout-[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?:-[0-9]{2}){2}-"
    rf"({THREAD_UUID})_{THREAD_UUID}\.jsonl"
)
CROSS_CHAT_RECEIPT_HEADER = re.compile(
    r"<codex_delegation>\n  <source_thread_id>(" + THREAD_UUID + r")</source_thread_id>\n  <input>"
)
CROSS_CHAT_RECEIPT_END = "</input>\n</codex_delegation>"
DELIVERY_MARKER = b'"type":"inter_agent_communication_metadata"'
MESSAGE_HEADER = b'[{"type":"input_text","text":"Message Type: MESSAGE\\n'
ASSIGNMENT_HEADER = b'[{"type":"input_text","text":"Message Type: NEW_TASK\\n'
CONTENT_FIELD = b',"content":'
PROVENANCE_FIELD = b',"internal_chat_message_metadata_passthrough":'
TURN_START_HEADER = re.compile(
    rb'^\{"timestamp":"[^"\\]{1,64}","ordinal":([0-9]{1,16}),'
    rb'"type":"event_msg","payload":\{"type":"task_started"[,}]'
)
TURN_CONTEXT_HEADER = re.compile(
    rb'^\{"timestamp":"[^"\\]{1,64}","ordinal":([0-9]{1,16}),'
    rb'"type":"turn_context","payload":\{"turn_id":'
)
TURN_END_EVENTS = {"task_complete": "completed", "task_completed": "completed",
                   "task_failed": "failed", "turn_aborted": "interrupted"}
LOG_ACTIVITY_ITEMS = {"AgentMessage", "Reasoning", "CommandExecution", "McpToolCall",
                      "CollabAgentToolCall", "FileChange", "WebSearch", "ImageView"}
LOG_ACTIVITY_RESPONSES = {"function_call", "function_call_output", "custom_tool_call",
                          "custom_tool_call_output", "reasoning", "web_search_call", "image_generation_call"}


def activity_query(history):
    # Probe the shape without reading any rows. Older histories can still
    # provide execution evidence even if their sleep projection is unavailable.
    params = dict.fromkeys(("thread", "turn", "limit", "turn_start", "now"), 0)
    for query in (SLEEP_ACTIVITY_SQL, ITEM_ACTIVITY_SQL):
        try:
            history.execute("EXPLAIN " + query, params)
            return query
        except sqlite3.OperationalError as exc:
            if not str(exc).startswith(("no such column:", "no such table:", "no such index:")):
                raise
    return None


def recent_turns(history, thread, limit):
    try:
        return history.execute(TURN_SOURCE_SQL, (thread, limit)).fetchall()
    except sqlite3.OperationalError as exc:
        if not str(exc).startswith("no such column:"):
            raise
        return history.execute(TURN_SQL, (thread, limit)).fetchall()


def turn_activity(history, thread, turn, archived, now, query, *, current=True, request=None):
    if not turn:
        return "unknown", 0, None
    status = turn["status"]
    started = turn["started_at"]
    start_ms = started * 1000 if type(started) is int and 0 < started <= now else 0
    completed = turn["completed_at"]
    if status in ("completed", "interrupted", "failed"):
        if (type(completed) is int and 0 < completed <= now
                and (started is None or 0 < start_ms <= completed * 1000)):
            return status, completed * 1000, None
        return status, start_ms, None
    if status != "inProgress":
        return "unknown", 0, None
    if archived or completed is not None or not start_ms:
        return "unconfirmed", start_ms, None
    last_ms = start_ms
    now_ms = now * 1000
    activity_order = wake_ms = None
    if query:
        params = {"thread": thread, "turn": turn["turn_id"], "limit": ITEM_LIMIT,
                  "turn_start": start_ms, "now": now_ms}
        activity = history.execute(query, params).fetchone()
        last_ms = activity[0] or start_ms
        if current and query == SLEEP_ACTIVITY_SQL:
            _, activity_order, sleep_start, sleep_end, sleep_id, sleep_item = activity
            if (type(sleep_start) is int and type(sleep_end) is int
                    and start_ms <= sleep_start <= sleep_end <= now_ms):
                duration = projected_sleep_duration(sleep_id, sleep_item)
                # Both sources use the native call ID. Their start timestamps
                # can differ, including when a prior call completed nearby.
                if duration is not None and (request is None or (
                        sleep_id == request.call_id and duration == request.duration_ms)):
                    wake_ms = sleep_end
                    last_ms = max(last_ms, wake_ms)
    return open_turn_activity(start_ms, now_ms, last_ms, request if current else None, activity_order, wake_ms)


def open_turn_activity(start_ms, now_ms, last_ms, request, activity_order=None, wake_ms=None):
    if (request is not None and start_ms <= request.requested_ms <= now_ms
            and not request.superseded and wake_ms is None
            and (type(activity_order) is not int or activity_order <= request.ordinal)):
        deadline = request.requested_ms + request.duration_ms
        if not request.returned and now_ms < deadline:
            return "sleeping", request.requested_ms, iso(deadline / 1000, "milliseconds")
        return "unconfirmed", request.requested_ms, None
    status = "running" if last_ms >= now_ms - FRESH_SECONDS * 1000 else "unconfirmed"
    return status, last_ms, None


def projected_sleep_duration(call_id, item):
    try:
        projection = json.loads(item) if item is not None else None
    except (TypeError, ValueError, RecursionError):
        return None
    if (isinstance(call_id, str) and call_id and isinstance(projection, dict)
            and projection.get("type") == "sleep" and projection.get("id") == call_id):
        duration = projection.get("durationMs")
        if type(duration) is int and 0 < duration <= MAX_SLEEP_MS:
            return duration
    return None


def iso(stamp, timespec="seconds"):
    if not isinstance(stamp, (int, float)) or not 0 < stamp < 253402300799:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec=timespec)


class CrossChatItem(NamedTuple):
    id: str
    sender: str
    recipient: str
    fingerprint: bytes
    at_ms: int
    received: bool

    @property
    def comparison_key(self):
        return self.sender, self.recipient, self.fingerprint


class CrossChatObservation(NamedTuple):
    item: CrossChatItem
    conflicted: bool = False


def cross_chat_item(thread, row, key):
    item_id, at_ms, item_type, item_json = row
    if (not isinstance(item_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", item_id)
            or type(at_ms) is not int or at_ms <= 0):
        return None
    try:
        item = json.loads(item_json)
        if item["type"] != item_type or item["id"] != item_id:
            return None
        received = item_type == "functionCallOutput"
        if received:
            if (item["namespace"] != "codex_app" or item["name"] != "send_message_to_thread"
                    or not re.fullmatch("fco_" + THREAD_UUID, item_id)):
                return None
            output = item["output"]
            envelope = CROSS_CHAT_RECEIPT_HEADER.match(output)
            if envelope is None or not output.endswith(CROSS_CHAT_RECEIPT_END):
                return None
            sender, recipient = envelope[1], thread
            body = output[envelope.end():-len(CROSS_CHAT_RECEIPT_END)]
        else:
            if (item["server"] != "codex_app" or item["tool"] != "send_message_to_thread"
                    or item["status"] != "completed" or item["error"] is not None):
                return None
            sender, recipient = thread, item["arguments"]["threadId"]
            result = item["result"]
            [ack] = result["content"]
            if (result.get("isError") or ack["type"] != "text"
                    or json.loads(ack["text"]) != {"threadId": recipient}
                    or not re.fullmatch(THREAD_UUID, recipient)):
                return None
            body = item["arguments"]["prompt"]
        if sender != recipient and isinstance(body, str):
            # Retain only an opaque, process-local comparison token. Native
            # send and receipt IDs are distinct, and content by itself is not an ID.
            fingerprint = hmac.digest(key, body.encode(), "sha256")
            return CrossChatItem(item_id, sender, recipient, fingerprint, at_ms, received)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


def pair_cross_chat_items(sends, receipts):
    # An older identical send can still explain a receipt, even when its age
    # prevents us from attributing that receipt. Separately projected times
    # can reverse slightly, so preserve both original timestamps when pairing.
    if not sends or not receipts:
        return
    sends.sort(key=lambda item: item.at_ms)
    receipts.sort(key=lambda item: item.at_ms)
    sent_times = [item.at_ms for item in sends]
    received_times = [item.at_ms for item in receipts]
    send = sends[0]
    possible_receipts = len(receipts) - bisect_left(received_times, send.at_ms - CROSS_CHAT_CLOCK_MARGIN_MS)
    for receipt in receipts:
        possible_sends = bisect_right(sent_times, receipt.at_ms + CROSS_CHAT_CLOCK_MARGIN_MS)
        if possible_sends > 1 or (possible_sends == 1 and possible_receipts > 1):
            yield receipt, None
        elif possible_sends == 1 and receipt.at_ms - send.at_ms <= CROSS_CHAT_PAIR_MS:
            yield receipt, send


def delivery(line, ordinal, header=MESSAGE_HEADER, turn_id=None):
    # The current compact rollout format places the native envelope ahead of
    # the body. Decode only the envelope and provenance, never the body.
    content_start = line.find(CONTENT_FIELD, 0, 2048 + len(CONTENT_FIELD))
    if content_start == -1 or not line.startswith(header, content_start + len(CONTENT_FIELD)):
        return None
    provenance_start = line.rfind(PROVENANCE_FIELD, max(0, len(line) - 4096))
    if provenance_start <= content_start or line[provenance_start - 1:provenance_start] != b"]":
        return None
    try:
        row = json.loads(line[:content_start] + line[provenance_start:])
        item = row["payload"]
        metadata = row["metadata"]
        if (row["type"] != "response_item" or type(row["ordinal"]) is not int or row["ordinal"] != ordinal + 1
                or item["type"] != "agent_message" or metadata["client_authored"] is not False
                or metadata.get("inherited_user_message")):
            return None
        passthrough = item["internal_chat_message_metadata_passthrough"]
        if turn_id is not None and passthrough["turn_id"] != turn_id:
            return None
        provenance = passthrough["content_item_metadata"]
        if not provenance or any(part["provenance"] != {"type": "tool", "namespace": "collaboration"}
                                 for part in provenance):
            return None
        event_id, author, recipient = item["id"], item["author"], item["recipient"]
        if (not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", event_id)
                or not all(isinstance(path, str) and 0 < len(path) <= 512 for path in (author, recipient))):
            return None
        timestamp = row["timestamp"]
        date = datetime.fromisoformat(timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp)
        if date.tzinfo is not None:
            return event_id, author, recipient, date.timestamp()
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError):
        return None


def rollout_deliveries(data, truncated):
    if truncated:
        data = data.partition(b"\n")[2]
    ordinal = None
    for line in data.split(b"\n")[:-1]:
        if ordinal is not None:
            event = delivery(line, ordinal)
            if event is not None:
                yield event
            ordinal = None
        # The adjacent native marker establishes receipt. A send request,
        # inherited item, task start, or agent completion is insufficient.
        if len(line) <= 512 and DELIVERY_MARKER in line:
            try:
                marker = json.loads(line)
                if (marker["type"] == "inter_agent_communication_metadata"
                        and marker["payload"]["trigger_turn"] is False and type(marker["ordinal"]) is int):
                    ordinal = marker["ordinal"]
            except (KeyError, TypeError, ValueError, RecursionError):
                continue


def parent_assignment(stream, turn, author, recipient):
    # Seek to the indexed turn start. Accept only the observed native sequence
    # and its exact turn IDs. Decode the envelope and provenance without the body.
    ordinal, offset = turn["rollout_ordinal"], turn["rollout_byte_offset"]
    if type(offset) is not int or offset < 0 or type(ordinal) is not int or ordinal < 0:
        return False
    try:
        stream.seek(offset)
        start = stream.readline(2048)
        start_header = TURN_START_HEADER.match(start)
        turn_id = turn["turn_id"]
        if not start.endswith(b"\n") or start_header is None or int(start_header[1]) != ordinal:
            return False
        started = json.loads(start)
        if (started["type"] != "event_msg" or started["payload"]["type"] != "task_started"
                or started["ordinal"] != ordinal or started["payload"]["turn_id"] != turn_id):
            return False
        context = stream.readline(65536)
        context_header = TURN_CONTEXT_HEADER.match(context)
        if (not context.endswith(b"\n") or context_header is None or int(context_header[1]) != ordinal + 1
                or not context.startswith(json.dumps(turn_id).encode() + b",", context_header.end())):
            return False
        marker_line = stream.readline(512)
        if not marker_line.endswith(b"\n") or DELIVERY_MARKER not in marker_line:
            return False
        marker = json.loads(marker_line)
        if (marker["type"] != "inter_agent_communication_metadata" or type(marker["ordinal"]) is not int
                or marker["ordinal"] != ordinal + 2 or marker["payload"]["trigger_turn"] is not True
                or len(marker["payload"]) != 1):
            return False
        message = stream.readline(MESSAGE_TAIL_BYTES)
        if not message.endswith(b"\n"):
            return False
        event = delivery(message, ordinal + 2, ASSIGNMENT_HEADER, turn_id)
        return event is not None and (event[1], event[2]) == (author, recipient)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return False


class SleepRequest(NamedTuple):
    call_id: str
    ordinal: int
    requested_ms: int
    duration_ms: int
    returned: bool = False
    superseded: bool = False


def native_sleep_request(record, payload, turn_id):
    provenance = payload.get("internal_chat_message_metadata_passthrough")
    metadata = record.get("metadata")
    identifier = payload.get("call_id")
    if (payload.get("namespace") != "clock" or payload.get("name") != "sleep"
            or not isinstance(identifier, str) or not 0 < len(identifier) <= 128
            or not isinstance(provenance, dict) or provenance.get("turn_id") != turn_id
            or not isinstance(metadata, dict) or metadata.get("client_authored") is not False):
        return None
    args = json.loads(payload["arguments"])
    duration = args.get("duration_ms") if isinstance(args, dict) else None
    if type(duration) is not int or not 0 < duration <= MAX_SLEEP_MS:
        return None
    stamp = datetime.fromisoformat(record["timestamp"])
    if stamp.tzinfo is None:
        return None
    return SleepRequest(identifier, record["ordinal"], round(stamp.timestamp() * 1000), duration)


class NativeSleep:
    def __init__(self):
        self.pending = set()
        self.overflow = False
        self.request = None

    def event(self, kind, item):
        if self.request is None or not isinstance(item, dict):
            return
        if (kind == "item_completed" and item.get("type") == "Extension"
                and item.get("kind") == "clock.sleep" and item.get("id") == self.request.call_id):
            self.request = self.request._replace(returned=True)
        elif item.get("type") in LOG_ACTIVITY_ITEMS:
            self.request = self.request._replace(superseded=True)

    def response(self, record, payload, turn_id, limit=None):
        kind, identifier = payload.get("type"), payload.get("call_id")
        if kind in ("function_call", "custom_tool_call"):
            sleep = native_sleep_request(record, payload, turn_id) if kind == "function_call" else None
            if sleep is not None:
                self.request = sleep._replace(superseded=bool(self.pending) or self.overflow)
            elif self.request is not None:
                self.request = self.request._replace(superseded=True)
            if isinstance(identifier, str):
                if limit is None or (len(identifier) <= 128 and len(self.pending) < limit):
                    self.pending.add(identifier)
                else:
                    self.overflow = True
        elif kind in ("function_call_output", "custom_tool_call_output"):
            if isinstance(identifier, str):
                self.pending.discard(identifier)
            if self.request is not None:
                if kind == "function_call_output" and identifier == self.request.call_id:
                    self.request = self.request._replace(returned=True)
                else:
                    self.request = self.request._replace(superseded=True)
        elif self.request is not None and (kind in ("reasoning", "web_search_call", "image_generation_call")
                                           or kind == "message" and payload.get("role") == "assistant"):
            self.request = self.request._replace(superseded=True)


def sleep_request(stream, size, turn):
    """Find the latest native clock request on the indexed turn."""
    offset, ordinal = turn["rollout_byte_offset"], turn["rollout_ordinal"]
    if (type(offset) is not int or not 0 <= offset < size or type(ordinal) is not int or ordinal < 0):
        return None
    turn_id = turn["turn_id"]
    stream.seek(offset)
    line = stream.readline(2048)
    start = TURN_START_HEADER.match(line)
    if not line.endswith(b"\n") or start is None or int(start[1]) != ordinal:
        return None
    if json.loads(line)["payload"]["turn_id"] != turn_id:
        return None

    # Large turns can still provide an exact-turn request within the tail.
    # The call itself must name the indexed turn, and every subsequent record
    # through EOF must be present so a newer turn or result cannot be missed.
    tail = max(stream.tell(), size - SLEEP_SCAN_BYTES)
    previous = ordinal
    aligned = True
    if tail > stream.tell():
        stream.seek(tail - 1)
        aligned = stream.read(1) == b"\n"
        previous = None
    records = stream.read(size - tail)
    if (len(records) != size - tail or not records.endswith(b"\n")
            or b'"namespace":"clock"' not in records or b'"name":"sleep"' not in records):
        return None
    if not aligned:
        records = records.partition(b"\n")[2]

    sleep = NativeSleep()
    for line in records[:-1].split(b"\n"):
        record = json.loads(line)
        sequence, record_type = record["ordinal"], record["type"]
        if (type(sequence) is not int or sequence <= ordinal
                or (previous is not None and sequence != previous + 1)):
            return None
        previous = sequence
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if record_type == "turn_context" and payload.get("turn_id") != turn_id:
            return None
        if record_type == "event_msg":
            if kind == "task_started" or kind in TURN_END_EVENTS:
                return None
            if kind in ("item_started", "item_completed") and payload.get("turn_id") == turn_id:
                sleep.event(kind, payload.get("item"))
        elif record_type == "response_item":
            sleep.response(record, payload, turn_id)
    return sleep.request


def native_timestamp_ms(record):
    stamp = datetime.fromisoformat(record["timestamp"])
    if stamp.tzinfo is None:
        raise ValueError("Missing rollout timezone")
    return round(stamp.timestamp() * 1000)


class ResumedRollout:
    """Keep only the verified continuation and its newest turn's metadata."""

    def __init__(self, raw, header, offset):
        payload = header["payload"]
        base = payload["history_base"]
        ordinal = header["ordinal"]
        base_offset = base["end_byte_offset"]
        if (header["type"] != "session_meta" or payload["id"] != raw or payload["session_id"] != raw
                or base["thread_id"] != raw or type(ordinal) is not int or ordinal <= 0
                or type(base["end_ordinal_exclusive"]) is not int or base["end_ordinal_exclusive"] != ordinal
                or type(base_offset) is not int or base_offset <= 0):
            raise ValueError("Unverified rollout continuation")
        self.raw = raw
        self.base_ordinal = self.ordinal = ordinal
        self.base_offset = base_offset
        self.offset = offset
        self.earliest_ms = native_timestamp_ms(header)
        self.turn = None
        self.has_context = False
        self.last_ms = 0
        self.sleep = NativeSleep()

    def advance(self, data):
        boundary = data.rfind(b"\n")
        if boundary < 0:
            return
        for line in data[:boundary].split(b"\n"):
            record = json.loads(line)
            ordinal, kind, payload = record["ordinal"], record["type"], record["payload"]
            if type(ordinal) is not int or ordinal != self.ordinal + 1 or kind == "session_meta":
                raise ValueError("Unexpected rollout sequence")
            self.ordinal = ordinal
            if isinstance(payload, dict):
                self.observe(record, kind, payload)
            self.offset += len(line) + 1

    def observe(self, record, kind, payload):
        subtype = payload.get("type")
        if kind == "event_msg" and subtype == "task_started":
            turn_id, started = payload["turn_id"], payload["started_at"]
            stamp = native_timestamp_ms(record)
            if (not isinstance(turn_id, str) or re.fullmatch(THREAD_UUID, turn_id) is None
                    or type(started) is not int or not 0 < started <= stamp // 1000
                    or stamp < max(self.earliest_ms, self.last_ms)):
                raise ValueError("Unverified rollout turn start")
            self.turn = {"turn_id": turn_id, "status": "inProgress", "started_at": started,
                         "completed_at": None, "rollout_ordinal": self.ordinal,
                         "rollout_byte_offset": self.offset}
            self.last_ms = stamp
            self.has_context = False
            self.sleep = NativeSleep()
        elif self.turn is None:
            return
        elif kind == "turn_context":
            self.has_context = payload.get("turn_id") == self.turn["turn_id"]
        elif kind == "event_msg" and subtype in TURN_END_EVENTS:
            if payload.get("turn_id") != self.turn["turn_id"] or self.turn["completed_at"] is not None:
                raise ValueError("Unverified rollout turn end")
            stamp = native_timestamp_ms(record)
            if stamp < self.last_ms:
                raise ValueError("Unordered rollout turn end")
            self.turn.update(status=TURN_END_EVENTS[subtype], completed_at=stamp // 1000)
            self.last_ms = stamp
        elif self.has_context and self.turn["completed_at"] is None:
            self.observe_activity(record, kind, payload, subtype)

    def observe_activity(self, record, kind, payload, subtype):
        turn_id = self.turn["turn_id"]
        if kind == "event_msg" and subtype in ("item_started", "item_completed"):
            if payload.get("thread_id") != self.raw or payload.get("turn_id") != turn_id:
                return
            item = payload.get("item")
            self.sleep.event(subtype, item)
            active = isinstance(item, dict) and item.get("type") in LOG_ACTIVITY_ITEMS
        elif kind == "response_item":
            provenance = payload.get("internal_chat_message_metadata_passthrough")
            metadata = record.get("metadata")
            if (not isinstance(provenance, dict) or provenance.get("turn_id") != turn_id
                    or not isinstance(metadata, dict) or metadata.get("client_authored") is not False):
                return
            self.sleep.response(record, payload, turn_id, RESUME_PENDING_LIMIT)
            active = (subtype in LOG_ACTIVITY_RESPONSES
                      or subtype == "message" and payload.get("role") == "assistant")
        else:
            return
        if active:
            self.last_ms = max(self.last_ms, native_timestamp_ms(record))

    def candidate(self, size):
        if self.offset != size or not self.has_context or self.turn is None:
            return None
        return self.turn.copy(), self.last_ms, self.sleep.request, (self.base_ordinal, self.base_offset)


def sleep_file_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def local_path(value):
    # Codex can store the same local Windows drive path with a long-path prefix.
    if value.startswith("\\\\?\\") and re.match(r"[A-Za-z]:\\", value[4:]):
        value = value[4:]
    return Path(value)


def label(value, limit=80):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return None
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        return None
    if any(ch in value for ch in "\\/:<>"):
        return None
    return value.strip()


def agent_inventory(state, root):
    inventory = {"total": 0, "direct": 0, "grandchildren": 0, "models": []}
    for row in state.execute(AGENT_INVENTORY_SQL, {"root": root}):
        for count in ("total", "direct", "grandchildren"):
            inventory[count] += row[count]
        inventory["models"].append([label(row["model"]), label(row["reasoning_effort"]), row["total"]])
    return inventory


def project(row):
    if row["project_id"]:
        return label(row["project_name"]) or "Unknown project"
    path = PureWindowsPath(row["cwd"] or "")
    parts = [p.casefold() for p in path.parts]
    if len(parts) >= 4 and parts[-4:-2] == ["documents", "codex"] and re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[-2]):
        return "Projectless"
    if "github" in parts[:-1] or "worktrees" in parts[:-1]:
        return label(path.name) or "Unknown workspace"
    return "Unknown workspace"


@contextmanager
def reader(path):
    # A live Codex WAL must already have its sidecars. Never open a missing
    # store or switch to immutable mode, which can hide committed WAL frames.
    if not all(Path(str(path) + suffix).is_file() for suffix in ("", "-wal", "-shm")):
        raise sqlite3.OperationalError("Local source unavailable")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        yield db


class Snapshot:
    def __init__(self, folder):
        self.folder = folder
        self.key = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.cache = None
        self.cached_at = 0
        self.message_sources = {}
        self.cross_chat_sources = {}
        self.cross_chat_observations = {}
        self.cross_chat_pair_receipts = {}
        self.cross_chat_ambiguous_receipts = set()
        self.cross_chat_retention_floor = 0
        self.turn_nodes = {}
        self.sleep_lock = threading.Lock()
        self.sleep_sources = OrderedDict()
        self.resume_lock = threading.Lock()
        self.resume_sources = OrderedDict()

    def alias(self, kind, raw):
        payload = (kind + "\0" + raw).encode("utf-8")
        return hmac.new(self.key, payload, hashlib.sha256).hexdigest()[:24]

    def read(self):
        with self.lock:
            return self._read_locked()

    def _read_locked(self):
        tick = time.monotonic()
        if self.cache is not None and tick - self.cached_at < CACHE_SECONDS:
            return self.cache
        try:
            turn_nodes = {}
            with reader(self.folder / "state_5.sqlite") as state, reader(self.folder / "thread_history_1.sqlite") as history:
                now = time.time()
                result = self.collect(state, history, now, turn_nodes)
            self.cache = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
            self.turn_nodes = turn_nodes
            self.cached_at = tick
            return self.cache
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            self.cache = None
            self.cross_chat_sources = {}
            self.turn_nodes = {}
            raise

    def rollout_file(self, sessions, raw, rollout, *, split=False):
        if not isinstance(rollout, str) or not rollout:
            return None
        try:
            path = local_path(rollout)
            if split:
                match = SPLIT_ROLLOUT.fullmatch(path.name)
                valid_name = match is not None and match[1] == raw
            else:
                valid_name = path.name.endswith("-" + raw + ".jsonl")
            if (not valid_name or not path.is_relative_to(local_path(str(self.folder / "sessions")))
                    or ".." in path.parts):
                return None
            resolved = local_path(str(path.resolve(strict=True)))
            if not resolved.is_relative_to(sessions) or (resolved.name != path.name if split
                    else not resolved.name.endswith("-" + raw + ".jsonl")):
                return None
            info = resolved.stat()
            if not stat.S_ISREG(info.st_mode):
                return None
            return resolved, info
        except (OSError, ValueError, RuntimeError):
            return None

    def resumed_turn(self, raw, rollout):
        if not isinstance(rollout, str) or SPLIT_ROLLOUT.fullmatch(local_path(rollout).name) is None:
            return None
        try:
            sessions = local_path(str((self.folder / "sessions").resolve(strict=True)))
            source = self.rollout_file(sessions, raw, rollout, split=True)
            if source is None:
                return None
            path, info = source
            version = sleep_file_version(info)
            with self.resume_lock:
                cached = self.resume_sources.get(raw)
                scan = None
                if cached is not None and cached[0] == path:
                    _, previous, scan, stalled = cached
                    self.resume_sources.move_to_end(raw)
                    if previous == version and (scan is None or stalled or scan.offset == info.st_size):
                        return scan.candidate(info.st_size) if scan is not None else None
                    # Codex appends to the open rollout. A replacement, shrink,
                    # or edit without growth requires revalidating from its header.
                    if previous != version and not (previous[:2] == version[:2]
                            and previous[2] < version[2] and previous[3] <= version[3]):
                        scan = None
                with path.open("rb") as stream:
                    if sleep_file_version(os.fstat(stream.fileno())) != version:
                        return None
                    try:
                        if scan is None:
                            header = stream.readline(RESUME_HEADER_BYTES)
                            if not header.endswith(b"\n"):
                                raise ValueError("Incomplete rollout header")
                            scan = ResumedRollout(raw, json.loads(header), stream.tell())
                        stream.seek(scan.offset)
                        data = stream.read(min(info.st_size - scan.offset, RESUME_SCAN_BYTES))
                    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
                        scan = None
                    if sleep_file_version(os.fstat(stream.fileno())) != version:
                        return None
                stalled = False
                if scan is not None:
                    try:
                        offset = scan.offset
                        scan.advance(data)
                        stalled = scan.offset == offset
                    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
                        scan = None
                self.resume_sources[raw] = path, version, scan, stalled
                self.resume_sources.move_to_end(raw)
                if len(self.resume_sources) > SLEEP_CACHE_LIMIT:
                    self.resume_sources.popitem(last=False)
                return scan.candidate(info.st_size) if scan is not None else None
        except (OSError, ValueError, RuntimeError):
            return None

    def current_turn(self, state, history, raw, turn, archived, now, query):
        request = None
        if not archived and turn is not None and "rollout_byte_offset" in turn.keys():
            row = state.execute("SELECT rollout_path FROM threads WHERE id = ? AND archived = 0", (raw,)).fetchone()
            if row is not None:
                rollout = row["rollout_path"]
                resumed = self.resumed_turn(raw, rollout)
                if resumed is not None:
                    native, stamp, local_request, base = resumed
                    same_turn = native["turn_id"] == turn["turn_id"]
                    projected_source = turn["rollout_ordinal"], turn["rollout_byte_offset"]
                    native_source = native["rollout_ordinal"], native["rollout_byte_offset"]
                    # Once the indexed turn is in this file, its exact start
                    # tuple can also establish continuity with the projection.
                    anchored = (projected_source == base or same_turn and projected_source == native_source
                        or history.execute(
                            "SELECT 1 FROM thread_turns WHERE thread_id = ? AND rollout_ordinal = ?"
                            " AND rollout_byte_offset = ? LIMIT 1", (raw, *base)).fetchone())
                    started_ms, now_ms = native["started_at"] * 1000, now * 1000
                    if anchored and started_ms <= stamp <= now_ms:
                        if same_turn:
                            if native["completed_at"] is None:
                                request = local_request
                            elif turn["status"] == "inProgress" and turn["completed_at"] is None:
                                visible = dict(turn, status=native["status"], completed_at=native["completed_at"])
                                return visible, visible["status"], stamp, None
                        elif (type(turn["rollout_ordinal"]) is int and native_source[0] > turn["rollout_ordinal"]
                              and all(value is None or type(value) is int and 0 < value * 1000 <= started_ms
                                      for value in (turn["started_at"], turn["completed_at"]))
                              and not history.execute("SELECT 1 FROM thread_turns WHERE thread_id = ?"
                                  " AND turn_id = ? LIMIT 1", (raw, native["turn_id"])).fetchone()):
                            if native["completed_at"] is not None:
                                return native, native["status"], stamp, None
                            status, stamp, wake = open_turn_activity(started_ms, now_ms, stamp, local_request)
                            return native, status, stamp, wake
                elif turn["status"] == "inProgress" and turn["completed_at"] is None:
                    request = self.turn_sleep(raw, rollout, turn)
        status, stamp, wake = turn_activity(history, raw, turn, archived, now, query, request=request)
        return turn, status, stamp, wake

    def turn_sleep(self, raw, rollout, turn):
        try:
            sessions = local_path(str((self.folder / "sessions").resolve(strict=True)))
            source = self.rollout_file(sessions, raw, rollout)
            if source is None:
                return None
            path, info = source
            version = sleep_file_version(info)
            key = (path, version, turn["turn_id"], turn["rollout_byte_offset"], turn["rollout_ordinal"])
            with self.sleep_lock:
                cached = self.sleep_sources.get(raw)
                if cached is not None and cached[0] == key:
                    self.sleep_sources.move_to_end(raw)
                    return cached[1]
                with path.open("rb") as stream:
                    if sleep_file_version(os.fstat(stream.fileno())) != version:
                        return None
                    try:
                        request = sleep_request(stream, info.st_size, turn)
                    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
                        request = None
                    if sleep_file_version(os.fstat(stream.fileno())) != version:
                        return None
                self.sleep_sources[raw] = key, request
                self.sleep_sources.move_to_end(raw)
                if len(self.sleep_sources) > SLEEP_CACHE_LIMIT:
                    self.sleep_sources.popitem(last=False)
                return request
        except (OSError, ValueError, RuntimeError):
            return None

    def source_deliveries(self, sessions, raw, rollout, cached):
        source = self.rollout_file(sessions, raw, rollout)
        if source is None:
            return None
        path, info = source
        try:
            key = (path, info.st_size, info.st_mtime_ns)
            if cached is not None and cached[0] == key:
                return cached
            offset = max(0, info.st_size - MESSAGE_TAIL_BYTES)
            with path.open("rb") as stream:
                stream.seek(offset)
                data = stream.read(MESSAGE_TAIL_BYTES)
            return key, tuple(rollout_deliveries(data, offset > 0))
        except (OSError, ValueError, RuntimeError):
            return None

    def collect_messages(self, state, visible, now):
        cutoff = now - MESSAGE_WINDOW_SECONDS
        if not visible:
            self.message_sources = {}
            return []
        placeholders = ",".join("?" for _ in visible)
        try:
            sources = state.execute(
                f"SELECT id, agent_path, rollout_path, updated_at_ms FROM threads WHERE id IN ({placeholders})",
                tuple(visible),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if str(exc).startswith("no such column:"):
                self.message_sources = {}
                return []
            raise

        paths = {}
        candidates = []
        for row in sources:
            raw = row["id"]
            root, parent, activity_ms = visible[raw]
            agent_path = row["agent_path"] or ("/root" if parent is None else None)
            route = root, agent_path
            paths[route] = None if route in paths else raw
            recent_ms = max(activity_ms, row["updated_at_ms"] or 0)
            if agent_path and row["rollout_path"] and recent_ms >= cutoff * 1000:
                candidates.append((recent_ms, raw, agent_path, row["rollout_path"]))

        self.message_sources, previous_sources = {}, self.message_sources
        if not candidates:
            return []
        try:
            sessions = local_path(str((self.folder / "sessions").resolve(strict=True)))
        except (OSError, RuntimeError):
            return []
        messages = {}
        families = {}
        for _, raw, agent_path, rollout in sorted(candidates, reverse=True)[:MESSAGE_SOURCE_LIMIT]:
            source = self.source_deliveries(sessions, raw, rollout, previous_sources.get(raw))
            if source is None:
                continue
            self.message_sources[raw] = source
            root, parent, _ = visible[raw]
            for event_id, author, recipient, stamp in source[1]:
                if recipient != agent_path or not cutoff <= stamp <= now:
                    continue
                sender = paths.get((root, author))
                if sender is None or sender == raw:
                    continue
                sender_parent = visible[sender][1]
                if sender != parent and (sender_parent is None or sender_parent not in (raw, parent)):
                    continue
                if sender_parent is not None:
                    if sender_parent not in families:
                        children = state.execute(MESSAGE_FAMILY_SQL, (sender_parent, MESSAGE_FAMILY_LIMIT + 1)).fetchall()
                        family = {}
                        if len(children) <= MESSAGE_FAMILY_LIMIT:
                            for child in children:
                                path = child["agent_path"]
                                family[path] = None if path in family else child["id"]
                        families[sender_parent] = family
                    if families[sender_parent].get(author) != sender:
                        continue
                message_id = self.alias("message", raw + "\0" + event_id)
                messages.setdefault(message_id, {"id": message_id, "from": self.alias("thread", sender),
                                                 "to": self.alias("thread", raw), "at": iso(stamp, "milliseconds")})
        return sorted(messages.values(), key=lambda item: (item["at"], item["id"]))[-MESSAGE_LIMIT:]

    def cross_chat_items(self, history, thread, cutoff, now_ms):
        version = tuple(history.execute(CROSS_CHAT_VERSION_SQL, {"thread": thread}).fetchone())
        cached = self.cross_chat_sources.get(thread)
        if cached and cached[0] == version and 0 <= now_ms - cached[1] < CROSS_CHAT_REFRESH_MS:
            return cached
        # The index bounds rows before filtering by type. The periodic refresh
        # covers backfilled records below the current ordinal watermarks.
        params = {"thread": thread, "cutoff": cutoff, "limit": CROSS_CHAT_PAGE_LIMIT,
                  "item_bytes": CROSS_CHAT_ITEM_BYTES}
        rows = history.execute(CROSS_CHAT_PAGE_SQL, params)
        items = tuple(item for row in rows if (item := cross_chat_item(thread, row, self.key)) is not None)
        return version, now_ms, items

    def retain_cross_chat_observations(self, cutoff, now_ms):
        floor = max(cutoff - 1, self.cross_chat_retention_floor)
        records = {native_id: record for native_id, record in self.cross_chat_observations.items()
                   if floor < record.item.at_ms}
        prior_receipts = {(True, receipt.id): CrossChatObservation(receipt)
                          for receipt in self.cross_chat_pair_receipts.values()}
        for _, _, items in self.cross_chat_sources.values():
            for item in items:
                if not floor < item.at_ms <= now_ms:
                    continue
                native_id = item.received, item.id
                previous = records.get(native_id) or prior_receipts.get(native_id)
                if previous is not None and (previous.conflicted or previous.item.comparison_key != item.comparison_key):
                    latest = max(previous.item, item, key=lambda candidate: candidate.at_ms)
                    records[native_id] = CrossChatObservation(latest, conflicted=True)
                elif previous is None or item.at_ms < previous.item.at_ms:
                    records[native_id] = CrossChatObservation(item)
                elif previous.item.at_ms > floor:
                    records[native_id] = previous

        # Revoke contradictory attribution before capacity eviction can hide the conflict.
        rejected_receipts = {native_id for native_id in prior_receipts
                             if native_id in records and records[native_id].conflicted}
        self.cross_chat_pair_receipts = {
            send_id: receipt for send_id, receipt in self.cross_chat_pair_receipts.items()
            if (True, receipt.id) not in rejected_receipts
        }
        if len(records) > CROSS_CHAT_RETAIN_LIMIT:
            times = sorted(record.item.at_ms for record in records.values())
            floor = times[-CROSS_CHAT_RETAIN_LIMIT - 1]
            # Evict by time, and prevent evicted evidence from re-entering via
            # a later page.
            self.cross_chat_retention_floor = floor
            records = {native_id: record for native_id, record in records.items() if record.item.at_ms > floor}
        self.cross_chat_observations = records
        self.cross_chat_ambiguous_receipts.intersection_update(records)

    def collect_cross_chat_messages(self, history, roots, now):
        now_ms = int(now * 1000)
        cutoff = now_ms - CROSS_CHAT_WINDOW_MS
        candidate_cutoff = cutoff - CROSS_CHAT_PAIR_MS
        try:
            self.cross_chat_sources = {root: self.cross_chat_items(history, root, candidate_cutoff, now_ms)
                                       for root in roots}
        except sqlite3.OperationalError as exc:
            if not str(exc).startswith(("no such column:", "no such table:", "no such index:")):
                raise
            self.cross_chat_sources = {}
            return []

        self.retain_cross_chat_observations(candidate_cutoff, now_ms)
        records = self.cross_chat_observations
        groups = defaultdict(lambda: ([], []))
        for record in records.values():
            if not record.conflicted and record.item.at_ms <= now_ms:
                item = record.item
                sends, receipts = groups[item.comparison_key]
                (receipts if item.received else sends).append(item)
        # A receipt evicted before its paired send can still resolve that send.
        # Keep its evidence for matching while the send remains in the ledger.
        for send_id, receipt in self.cross_chat_pair_receipts.items():
            if send_id in records and (True, receipt.id) not in records and receipt.at_ms <= now_ms:
                _, receipts = groups[receipt.comparison_key]
                receipts.append(receipt)

        messages = []
        pair_receipts = {}
        for sends, receipts in groups.values():
            paired = {}
            for receipt, send in pair_cross_chat_items(sends, receipts):
                receipt_id = True, receipt.id
                if send is None:
                    self.cross_chat_ambiguous_receipts.add(receipt_id)
                elif receipt_id not in self.cross_chat_ambiguous_receipts:
                    paired[receipt_id] = send
                    pair_receipts[False, send.id] = receipt
            for item in receipts + sends:
                native_id = item.received, item.id
                if (item.at_ms < cutoff or native_id not in records or native_id in pair_receipts
                        or item.sender not in roots or item.recipient not in roots):
                    continue
                send = paired.get(native_id) if item.received else item
                kind = "cross-chat-receipt" if item.received else "cross-chat-send"
                owner = item.recipient if item.received else item.sender
                messages.append({
                    "id": self.alias(kind, owner + "\0" + item.id),
                    "from": self.alias("thread", item.sender),
                    "to": self.alias("thread", item.recipient),
                    "sentAt": iso(send.at_ms / 1000, "milliseconds") if send else None,
                    "receivedAt": iso(item.at_ms / 1000, "milliseconds") if item.received else None,
                })
        self.cross_chat_pair_receipts = pair_receipts
        messages.sort(key=lambda item: (item["receivedAt"] or item["sentAt"], item["id"]))
        return messages[-CROSS_CHAT_LIMIT:]

    def assigned_turns(self, raw, parent, turns):
        try:
            with reader(self.folder / "state_5.sqlite") as state:
                row = state.execute(PARENT_ASSIGNMENT_SQL, (raw, parent)).fetchone()
                if row is None or not row["agent_path"]:
                    return set()
                grandparent = row["grandparent"]
                author = row["author"] or ("/root" if grandparent is None else None)
                if not author or author == row["agent_path"]:
                    return set()
                if grandparent is not None:
                    # Agent paths can be reused within a family. Skip ambiguous senders.
                    family = state.execute(MESSAGE_FAMILY_SQL, (grandparent, MESSAGE_FAMILY_LIMIT + 1)).fetchall()
                    if (len(family) > MESSAGE_FAMILY_LIMIT
                            or [child["id"] for child in family if child["agent_path"] == author] != [parent]):
                        return set()
            sessions = local_path(str((self.folder / "sessions").resolve(strict=True)))
            source = self.rollout_file(sessions, raw, row["rollout_path"])
            if source is None:
                return set()
            with source[0].open("rb") as stream:
                return {turn["turn_id"] for turn in turns if parent_assignment(stream, turn, author, row["agent_path"])}
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            return set()

    def read_turns(self, agent_id):
        with self.lock:
            if agent_id not in self.turn_nodes:
                return None
            # Detail requests share the wall's visibility and expiry even if
            # no client is polling the wall. Unknown aliases never refresh it.
            self._read_locked()
            node = self.turn_nodes.get(agent_id)
        if node is None:
            return None
        raw, parent, archived = node
        with reader(self.folder / "state_5.sqlite") as state, reader(self.folder / "thread_history_1.sqlite") as history:
            turns = recent_turns(history, raw, RECENT_TURN_LIMIT)
            now = time.time()
            query = activity_query(history) if any(turn["status"] == "inProgress" for turn in turns) else None
            current = self.current_turn(state, history, raw, turns[0], archived, now, query) if turns else None
            visible_turns = turns
            if current is not None:
                older = turns[1:] if current[0]["turn_id"] == turns[0]["turn_id"] else turns[:RECENT_TURN_LIMIT - 1]
                visible_turns = [current[0], *older]
            result = []
            for index, turn in enumerate(visible_turns):
                if index == 0:
                    _, status, _, wake = current
                else:
                    status, _, wake = turn_activity(history, raw, turn, archived, now, query, current=False)
                detail = {
                    "id": self.alias("turn", turn["turn_id"]),
                    "status": status,
                    "startedAt": iso(turn["started_at"]), "completedAt": iso(turn["completed_at"]),
                    "fromParent": False,
                }
                if wake:
                    detail["sleepWakeAt"] = wake
                result.append(detail)
        if turns and parent is not None and "rollout_byte_offset" in turns[0].keys():
            assigned = self.assigned_turns(raw, parent, turns)
            for turn, detail in zip(visible_turns, result):
                detail["fromParent"] = turn["turn_id"] in assigned
        with self.lock:
            if self.turn_nodes.get(agent_id) != node:
                return None
        return {"agentId": agent_id, "turns": result}

    def collect(self, state, history, now, turn_nodes=None):
        query = activity_query(history)
        # Each seed query traverses an ordered index (rowid for new turns).
        # Resolve helper activity back to its root even if the root is old.
        turns = history.execute(
            "SELECT thread_id, started_at FROM thread_turns ORDER BY rowid DESC LIMIT ?", (SEED_LIMIT,)
        )
        recent = {}
        for row in turns:
            started = row[1]
            stamp = started if type(started) is int and 0 < started <= now else 0
            recent[row[0]] = max(recent.get(row[0], 0), stamp)
        updates = state.execute(
            "SELECT id, updated_at_ms FROM threads ORDER BY updated_at_ms DESC, id DESC LIMIT ?", (SEED_LIMIT,)
        )
        for row in updates:
            recent[row[0]] = max(recent.get(row[0], 0), (row[1] or 0) / 1000)

        # Reserve independent discovery for user chats during bursts of
        # internal activity that can consume both general recency windows.
        for row in state.execute(INTERACTIVE_SEEDS_SQL, (CHAT_LIMIT,)):
            recent[row[0]] = max(recent.get(row[0], 0), (row[1] or 0) / 1000)

        member_roots = {}
        root_eligible = {}
        parent_cache = {}
        clipped = False
        for seed in sorted(recent, key=recent.get, reverse=True):
            path = [seed]
            while len(path) <= DEPTH_LIMIT:
                child = path[-1]
                if child not in parent_cache:
                    edge = state.execute(
                        "SELECT parent_thread_id FROM thread_spawn_edges WHERE child_thread_id = ?", (child,)
                    ).fetchone()
                    parent_cache[child] = edge[0] if edge else None
                parent = parent_cache[child]
                if parent is None:
                    if child not in root_eligible:
                        root_eligible[child] = state.execute(ROOT_SQL, (child,)).fetchone() is not None
                    if root_eligible[child]:
                        for member in path:
                            member_roots[member] = child
                    break
                if parent in path:
                    clipped = True
                    break
                path.append(parent)
            else:
                clipped = True

        # Any member of a discovered path may be active, including an ancestor
        # outside the seed windows. Read each latest turn once per snapshot.
        activities = {}

        def activity(raw, archived=None):
            if raw not in activities:
                turn = next(iter(recent_turns(history, raw, 1)), None)
                if archived is None and turn and turn["status"] == "inProgress":
                    flag = state.execute("SELECT archived FROM threads WHERE id = ?", (raw,)).fetchone()
                    archived = flag is None or flag[0]
                turn, status, stamp, _ = self.current_turn(state, history, raw, turn, archived, now, query)
                activities[raw] = turn, status, stamp
            return activities[raw]

        def member_priority(raw):
            _, status, stamp = activity(raw)
            return status == "running", stamp, recent.get(raw, 0)

        tree = {}
        for raw in sorted(member_roots, key=member_priority, reverse=True):
            root = member_roots[raw]
            if root not in tree and len(tree) >= CHAT_LIMIT:
                clipped = True
                continue
            members = tree.setdefault(root, {})
            path = []
            member = raw
            while member is not None and member not in members:
                path.append(member)
                member = parent_cache[member]
            if len(members) + len(path) > NODE_LIMIT:
                clipped = True
                continue
            for member in reversed(path):
                members[member] = parent_cache[member]

        chats = []
        message_nodes = {}
        for root, members in tree.items():
            # Prioritize paths to recently active descendants, then fill out
            # all other branches breadth first within the per-chat bound.
            queue = deque(members)
            while queue:
                parent = queue.popleft()
                edges = state.execute(
                    "SELECT child_thread_id FROM thread_spawn_edges WHERE parent_thread_id = ? LIMIT ?",
                    (parent, NODE_LIMIT + 1),
                )
                for (child,) in edges:
                    if child in members:
                        continue
                    if len(members) >= NODE_LIMIT:
                        clipped = True
                        break
                    members[child] = parent
                    queue.append(child)

            nodes = []
            visible = set()
            chat_project = "Unknown workspace"
            latest_ms = running_ms = 0
            for raw, parent in members.items():
                if parent is not None and parent not in visible:
                    clipped = True
                    continue
                row = state.execute(THREAD_SQL, (raw,)).fetchone()
                if row is None:
                    clipped = True
                    continue
                node_id = self.alias("thread", raw)
                if parent is None:
                    name = label(row["name"]) or "Chat " + node_id[:5]
                    chat_project = project(row)
                else:
                    name = label(row["agent_nickname"]) or "Agent " + node_id[:5]
                turn, status, stamp = activity(raw, row["archived"])
                latest_ms = max(latest_ms, stamp)
                if status == "running":
                    running_ms = max(running_ms, stamp)
                nodes.append({
                    "id": node_id, "parentId": self.alias("thread", parent) if parent else None,
                    "label": name, "model": label(row["model"]), "effort": label(row["reasoning_effort"]),
                    "status": status, "turnId": self.alias("turn", turn["turn_id"]) if turn else None,
                    "startedAt": iso(turn["started_at"]) if turn else None,
                    "completedAt": iso(turn["completed_at"]) if turn else None,
                })
                visible.add(raw)
                if turn_nodes is not None:
                    turn_nodes[node_id] = raw, parent, row["archived"]
                message_nodes[raw] = (root, parent, stamp)
            if nodes:
                root_node = nodes[0]
                status = root_node["status"]
                if running_ms:
                    status = "running"
                elif any(n["status"] == "unconfirmed" for n in nodes):
                    status = "unconfirmed"
                elif any(n["status"] == "sleeping" for n in nodes):
                    status = "sleeping"
                chats.append({"id": root_node["id"], "title": root_node["label"], "project": chat_project,
                              "status": status, "nodes": nodes,
                              "agentInventory": agent_inventory(state, root),
                              "lastRunningActivityAt": iso(running_ms / 1000, "milliseconds"),
                              "lastActivityAt": iso(latest_ms / 1000, "milliseconds")})

        chats.sort(key=lambda chat: (chat["lastRunningActivityAt"] or "", chat["lastActivityAt"] or ""),
                   reverse=True)
        scope = (f"Latest {SEED_LIMIT} turn entries, {SEED_LIMIT} updates and {CHAT_LIMIT} interactive chats across local projects. "
                 f"Up to {CHAT_LIMIT} unarchived root chats and {NODE_LIMIT} nodes each. "
                 f"A pulse means Codex recorded a start or execution activity for that open turn in the last {FRESH_SECONDS} seconds. "
                 "A recorded sleep request stays quiet until its expected wake. An open turn with no recent "
                 "evidence is unconfirmed and may still be working. Missing history shows as unknown.")
        if clipped:
            scope += " Some chats or branches are outside this snapshot."
        roots = {raw for raw, (_, parent, _) in message_nodes.items() if parent is None}
        return {"observedAt": iso(now, "milliseconds"), "chats": chats, "scope": scope,
                "messageSession": self.alias("session", "messages"),
                "messages": self.collect_messages(state, message_nodes, now),
                "crossChatMessages": self.collect_cross_chat_messages(history, roots, now)}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        # Windows otherwise permits a second listener to reuse an address.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        # A dropped client or malformed source must not put private data in logs.
        pass

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code, b"Request unavailable.", "text/plain")

    def reply(self, code, content, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(content)

    def do_GET(self):
        authority = f"{HOST}:{self.server.server_port}"
        hosts = [[authority]]
        origins_allowed = [["http://" + authority]]
        if self.server.server_port == 80:
            hosts.append([HOST])
            origins_allowed.append(["http://" + HOST])
        origins = self.headers.get_all("Origin", [])
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        if (self.headers.get_all("Host", []) not in hosts
                or (origins and origins not in origins_allowed)
                or (sites and sites not in (["same-origin"], ["none"]))):
            self.send_error(403)
            return
        try:
            if self.path in ("/", "/index.html"):
                # A static copy, even on localhost, should play the offline demo.
                page = INDEX.read_bytes().replace(b"<body>", b"<body data-live-server>", 1)
                self.reply(200, page, "text/html")
            elif self.path == "/api/live":
                self.reply(200, self.server.snapshot.read(), "application/json")
            elif (match := re.fullmatch(r"/api/turns/([0-9a-f]{24})", self.path)) is not None:
                turns = self.server.snapshot.read_turns(match[1])
                if turns is None:
                    self.send_error(404)
                else:
                    payload = json.dumps(turns, ensure_ascii=True, separators=(",", ":")).encode()
                    self.reply(200, payload, "application/json")
            else:
                self.send_error(404)
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            self.send_error(503)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Choose a port from 1 through 65535.")
    try:
        with Server((HOST, args.port), Handler) as server:
            server.snapshot = Snapshot(Path.home() / ".codex")
            print(f"Starbranch is available at http://{HOST}:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except OSError:
        parser.exit(1, "Starbranch could not open the local listener. Choose another port.\n")


if __name__ == "__main__":
    main()
