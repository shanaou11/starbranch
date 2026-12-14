"""Focused regressions using synthetic files and in-memory SQLite."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import starbranch as sb


NOW = 1_800_000_000
ROOT = "00000000-0000-0000-0000-000000000001"
CHILD = "00000000-0000-0000-0000-000000000002"
SEGMENT = "00000000-0000-0000-0000-000000000003"
TURN = "00000000-0000-0000-0000-000000000004"
PRIOR = "00000000-0000-0000-0000-000000000005"
BASE = 12
BASE_OFFSET = 9000


def compact(value):
    return json.dumps(value, separators=(",", ":"))


def record(ordinal, kind, payload, stamp, **fields):
    return (compact(dict(timestamp=sb.iso(stamp), ordinal=ordinal, type=kind, payload=payload, **fields))
            + "\n").encode()


def projected(turn_id, ordinal, offset, status="inProgress", started=NOW - 120, completed=None):
    return dict(turn_id=turn_id, rollout_ordinal=ordinal, rollout_byte_offset=offset, status=status,
                started_at=started, completed_at=completed)


def delivered(ordinal, *, assignment=False, author="/root", recipient="/root/sol"):
    kind = "NEW_TASK" if assignment else "MESSAGE"
    marker = record(ordinal, "inter_agent_communication_metadata", {"trigger_turn": assignment}, NOW - 2)
    content = [{"type": "input_text", "text": f"Message Type: {kind}\nSynthetic private body"}]
    provenance = {"turn_id": TURN, "content_item_metadata": [
        {"provenance": {"type": "tool", "namespace": "collaboration"}}]}
    item = record(ordinal + 1, "response_item",
                  dict(type="agent_message", id="fixture_message", author=author, recipient=recipient,
                       content=content, internal_chat_message_metadata_passthrough=provenance),
                  NOW - 2, metadata={"client_authored": False})
    return marker + item


def delivered_final_answer(ordinal, *, assignment=False):
    ordinary_header = b"Message Type: NEW_TASK" if assignment else b"Message Type: MESSAGE"
    return (delivered(ordinal, assignment=assignment)
            .replace(ordinary_header, b"Message Type: FINAL_ANSWER")
            .replace(b'"fixture_message"', b'"fixture_final_answer"'))


def cross_send(item_id, recipient, text):
    return {
        "id": item_id, "type": "mcpToolCall", "arguments": {"threadId": recipient, "prompt": text},
        "server": "codex_app", "tool": "send_message_to_thread", "status": "completed", "error": None,
        "result": {"content": [{"type": "text", "text": compact({"threadId": recipient})}]},
    }


def cross_receipt(item_id, sender, text, extra=""):
    return {
        "id": "fco_" + item_id, "type": "functionCallOutput",
        "output": f"<codex_delegation>\n  <source_thread_id>{sender}</source_thread_id>\n  <input>"
                  + text + sb.CROSS_CHAT_RECEIPT_END + extra,
        "namespace": "codex_app", "name": "send_message_to_thread",
    }


class CollectorTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory(prefix="starbranch-synthetic-"))
        self.snapshot = sb.Snapshot(Path(home))
        sessions = Path(home) / "sessions"
        sessions.mkdir()
        self.split = sessions / f"rollout-2026-01-01T00-00-00-{CHILD}_{SEGMENT}.jsonl"
        self.state = self.database()
        self.history = self.database()
        self.state.executescript("""
            CREATE TABLE threads (
                id, agent_path, rollout_path, updated_at_ms, archived DEFAULT 0,
                name, agent_nickname, model, reasoning_effort, cwd, project_id,
                preview DEFAULT 'fixture', source DEFAULT 'cli', thread_source,
                attached_thread_parent_id
            );
            CREATE TABLE thread_spawn_edges (parent_thread_id, child_thread_id);
            CREATE TABLE projects (id, name);
        """)
        self.state.executemany("""
            INSERT INTO threads (id, agent_path, rollout_path, updated_at_ms, attached_thread_parent_id)
            VALUES (?, ?, ?, ?, ?)
        """, [
            (ROOT, None, None, 0, None), (CHILD, "/root/sol", str(self.split), (NOW - 1) * 1000, ROOT),
        ])
        self.state.execute("INSERT INTO thread_spawn_edges VALUES (?, ?)", (ROOT, CHILD))
        self.history.executescript("""
            CREATE TABLE thread_turns (
                thread_id, turn_id, status, started_at, completed_at, rollout_ordinal, rollout_byte_offset
            );
            CREATE TABLE thread_items (
                thread_id, item_id, created_at_ms, item_type, item_json, rollout_ordinal,
                updated_at_ordinal, turn_id, started_at_ms, completed_at_ms
            );
            CREATE INDEX idx_thread_items_page ON thread_items (thread_id, rollout_ordinal);
            CREATE INDEX idx_thread_items_updated_page ON thread_items (thread_id, updated_at_ordinal);
            CREATE INDEX idx_thread_items_by_turn_updated_page
                ON thread_items (thread_id, turn_id, updated_at_ordinal);
        """)
        self.header = record(BASE, "session_meta", {
            "id": CHILD, "session_id": CHILD,
            "history_base": {"thread_id": CHILD, "end_ordinal_exclusive": BASE, "end_byte_offset": BASE_OFFSET},
        }, NOW - 180)
        self.start = record(BASE + 1, "event_msg", {
            "type": "task_started", "turn_id": TURN, "started_at": NOW - 120,
        }, NOW - 120)
        self.context = record(BASE + 2, "turn_context", {"turn_id": TURN, "model": "synthetic"}, NOW - 120)
        self.current = projected(TURN, BASE + 1, len(self.header))
        self.previous = projected(PRIOR, BASE, BASE_OFFSET, "completed", NOW - 180, NOW - 150)

    def database(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        return db

    def index(self, turn):
        self.history.execute("""
            INSERT INTO thread_turns VALUES (
                :thread, :turn_id, :status, :started_at, :completed_at, :rollout_ordinal, :rollout_byte_offset
            )
        """, dict(turn, thread=CHILD))

    def write_split(self, suffix):
        self.split.write_bytes(self.header + self.start + self.context + suffix)

    def write_ordinary(self, data):
        ordinary = self.split.with_name(f"rollout-fixture-{CHILD}.jsonl")
        ordinary.write_bytes(data)
        self.state.execute("UPDATE threads SET rollout_path = ? WHERE id = ?", (str(ordinary), CHILD))

    def native_activity(self, ordinal, *, thread=CHILD, turn=TURN):
        return record(ordinal, "event_msg", {
            "type": "item_completed", "thread_id": thread, "turn_id": turn, "item": {"type": "CommandExecution"},
        }, NOW - 1)

    def current_status(self, turn=None, *, reasons=None):
        return self.snapshot.current_turn(self.state, self.history, CHILD, turn or self.current,
                                          False, NOW, sb.activity_query(self.history), reasons=reasons)

    @contextmanager
    def reader(self, path):
        yield self.state if path.name == "state_5.sqlite" else self.history

    def test_same_indexed_turn_uses_verified_native_execution(self):
        self.index(self.current)
        self.write_split(self.native_activity(BASE + 3))
        turn, status, stamp, wake, checked = self.current_status()
        self.assertEqual((turn["turn_id"], status, stamp, wake, checked), (TURN, "running", (NOW - 1) * 1000, None, True))

    def test_wrong_turn_or_thread_does_not_refresh_status(self):
        self.write_split(self.native_activity(BASE + 3, thread=ROOT) + self.native_activity(BASE + 4, turn=PRIOR))
        self.assertEqual(self.current_status()[1], "unconfirmed")

    def test_large_complete_record_advances_across_refreshes(self):
        large = record(BASE + 3, "response_item", {"type": "projected_other", "data": "x" * sb.RESUME_SCAN_BYTES},
                       NOW - 2)
        self.write_split(large + self.native_activity(BASE + 4))
        cold_reasons = set()
        self.assertEqual(self.current_status(reasons=cold_reasons)[1:], ("unconfirmed", (NOW - 120) * 1000, None, False))
        self.assertEqual(cold_reasons, {"limited"})
        warm_reasons = set()
        self.assertEqual(self.current_status(reasons=warm_reasons)[1:], ("running", (NOW - 1) * 1000, None, True))
        self.assertEqual(warm_reasons, set())

    def test_verified_quiet_turn_has_no_evidence_gap(self):
        self.write_split(b"")
        reasons = set()
        self.assertEqual(self.current_status(reasons=reasons)[1:], ("unconfirmed", (NOW - 120) * 1000, None, True))
        self.assertEqual(reasons, set())

    def test_split_header_cap_differs_from_a_short_incomplete_header(self):
        oversized = self.header[:-1] + b" " * sb.RESUME_HEADER_BYTES + b"\n"
        self.split.write_bytes(oversized + self.start + self.context)
        turn = dict(self.current, rollout_byte_offset=len(oversized))
        self.index(turn)
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        for _ in range(2):
            reasons = set()
            self.assertEqual(self.current_status(turn, reasons=reasons)[1:], ("unconfirmed", (NOW - 120) * 1000,
                                                                              None, False))
            self.assertEqual(reasons, {"limited"})
        message_reasons = set()
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=message_reasons),
                         ([], "unavailable"))
        self.assertEqual(message_reasons, {"limited"})

        self.split.write_bytes(self.header[:-1])
        for _ in range(2):
            reasons = set()
            self.assertFalse(self.current_status(turn, reasons=reasons)[-1])
            self.assertEqual(reasons, {"verification"})
        message_reasons = set()
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=message_reasons),
                         ([], "unavailable"))
        self.assertEqual(message_reasons, {"verification"})

    def test_many_large_continuations_all_make_progress_in_stable_order(self):
        large = record(BASE + 3, "response_item", {"data": "x" * (600 * 1024)}, NOW - 2)
        sources = []
        for seq in range(100, 165):
            raw = f"00000000-0000-0000-0000-{seq:012d}"
            path = self.split.with_name(self.split.name.replace(CHILD, raw))
            header = self.header.replace(CHILD.encode(), raw.encode())
            path.write_bytes(header + self.start + self.context + large + self.native_activity(BASE + 4, thread=raw))
            sources.append((raw, str(path)))
        self.assertTrue(all(self.snapshot.resumed_turn(*source) is None for source in sources))
        self.assertTrue(all(self.snapshot.resumed_turn(*source) is not None for source in sources))

    def test_record_above_cap_and_ordinal_gap_never_establish_continuity(self):
        for name, suffix in {
            "over cap": record(BASE + 3, "response_item", {"data": "x" * 2048}, NOW - 2)
                        + self.native_activity(BASE + 4),
            "ordinal gap": self.native_activity(BASE + 4),
        }.items():
            with self.subTest(name=name), patch.object(sb, "RESUME_RECORD_BYTES", 1024):
                self.write_split(suffix)
                for _ in range(2):
                    reasons = set()
                    self.assertEqual(self.current_status(reasons=reasons)[1:],
                                     ("unconfirmed", (NOW - 120) * 1000, None, False))
                    self.assertEqual(reasons, {"limited"} if name == "over cap" else {"verification"})

    def test_oversized_earlier_record_no_longer_blocks_an_independent_index_anchor(self):
        oversized = record(BASE + 1, "response_item", {"data": "x" * 2048}, NOW - 130)
        start = record(BASE + 2, "event_msg", {
            "type": "task_started", "turn_id": TURN, "started_at": NOW - 120,
        }, NOW - 120)
        context = record(BASE + 3, "turn_context", {"turn_id": TURN}, NOW - 120)
        self.split.write_bytes(self.header + oversized + start + context + self.native_activity(BASE + 4))
        with patch.object(sb, "RESUME_RECORD_BYTES", 1024):
            self.assertEqual(self.current_status(self.previous)[1], "completed")
            latest = projected(TURN, BASE + 2, len(self.header) + len(oversized))
            self.index(latest)
            self.assertEqual(self.current_status(latest)[1], "running")

    def test_incomplete_append_is_retried_after_file_grows(self):
        activity = self.native_activity(BASE + 3)
        self.write_split(activity[:-1])
        self.assertEqual(self.current_status()[1], "unconfirmed")
        fresh_projection = dict(self.current, started_at=NOW - 20)
        self.assertEqual(self.current_status(fresh_projection)[1], "unconfirmed")
        with self.split.open("ab") as stream:
            stream.write(b"\n")
        self.assertEqual(self.current_status()[1], "running")

    def test_rewrite_with_growth_revalidates_the_scan_boundary(self):
        self.write_split(self.native_activity(BASE + 3, turn=PRIOR))
        self.assertEqual(self.current_status()[1], "unconfirmed")
        changed = record(BASE + 3, "response_item", {"data": "x" * 1024}, NOW - 2)
        self.write_split(changed + self.native_activity(BASE + 4))
        self.assertEqual(self.current_status()[1], "running")

    def test_native_sleep_and_projected_terminal_take_precedence(self):
        sleep = record(BASE + 3, "response_item", {
            "type": "function_call", "namespace": "clock", "name": "sleep", "call_id": "fixture_clock",
            "arguments": compact({"duration_ms": 20_000}),
            "internal_chat_message_metadata_passthrough": {"turn_id": TURN},
        }, NOW - 2, metadata={"client_authored": False})
        self.write_split(sleep)
        self.assertEqual(self.current_status()[1], "sleeping")
        self.assertEqual(self.current_status(dict(self.current, status="failed", completed_at=NOW - 1))[1], "failed")
        ended = record(BASE + 4, "event_msg", {"type": "task_complete", "turn_id": TURN}, NOW - 1)
        with self.split.open("ab") as stream:
            stream.write(ended)
        self.assertEqual(self.current_status()[1], "completed")

    def test_old_in_progress_row_stays_unconfirmed(self):
        old = projected(PRIOR, BASE, BASE_OFFSET, started=NOW - 2)
        status, _, wake = sb.turn_activity(self.history, CHILD, old, False, NOW, sb.SLEEP_ACTIVITY_SQL, current=False)
        self.assertEqual((status, wake), ("unconfirmed", None))

    def test_ordinary_tail_resolves_terminal_and_flags_a_newer_turn(self):
        active = projected(TURN, BASE + 1, 0, started=NOW - 10)
        start = record(BASE + 1, "event_msg", {"type": "task_started", "turn_id": TURN, "started_at": NOW - 10},
                       NOW - 10)
        terminal = record(BASE + 2, "event_msg", {"type": "task_complete", "turn_id": TURN}, NOW - 2)
        self.write_ordinary(start + terminal)
        self.assertEqual(self.current_status(active)[1:], ("completed", (NOW - 2) * 1000, None, True))
        later = record(BASE + 3, "event_msg", {"type": "task_started", "turn_id": PRIOR, "started_at": NOW - 1},
                       NOW - 1)
        self.write_ordinary(start + terminal + later)
        self.assertEqual(self.current_status(active)[1:], ("unconfirmed", (NOW - 10) * 1000, None, False))

    def test_verified_split_delivery_and_unindexed_parent_assignment(self):
        self.index(self.previous)
        self.write_split(delivered(BASE + 3, assignment=True) + delivered(BASE + 5) + delivered_final_answer(BASE + 7))
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        events, evidence = self.snapshot.collect_messages(self.state, self.history, visible, NOW)
        self.assertEqual(evidence, "available")
        self.assertEqual(events, [{
            "id": self.snapshot.alias("message", CHILD + "\0fixture_message"),
            "from": self.snapshot.alias("thread", ROOT), "to": self.snapshot.alias("thread", CHILD),
            "at": sb.iso(NOW - 2, "milliseconds"),
        }])
        alias = self.snapshot.alias("thread", CHILD)
        self.snapshot.turn_nodes[alias] = CHILD, ROOT, False
        with patch.object(sb, "reader", self.reader), patch.object(sb.time, "time", return_value=NOW), \
                patch.object(self.snapshot, "_read_locked"):
            detail = self.snapshot.read_turns(alias)
        self.assertEqual([row["fromParent"] for row in detail["turns"]], [True, False])
        self.assertEqual(detail["evidence"]["parentAssignments"], "partial")
        self.assertNotIn("Synthetic private body", compact(detail))

    def test_unanchored_segment_never_proves_a_delivery(self):
        self.write_split(delivered(BASE + 3))
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        reasons = set()
        result = self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=reasons)
        self.assertEqual(result, ([], "unavailable"))
        self.assertEqual(reasons, {"verification"})
        self.index(self.current)
        events, evidence = self.snapshot.collect_messages(self.state, self.history, visible, NOW)
        self.assertEqual((len(events), evidence), (1, "available"))

    def test_known_delivery_marker_without_valid_provenance_is_partial(self):
        self.index(self.previous)
        wrong = delivered(BASE + 3).replace(b'"namespace":"collaboration"', b'"namespace":"other"')
        self.write_split(wrong)
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        reasons = set()
        result = self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=reasons)
        self.assertEqual(result, ([], "partial"))
        self.assertEqual(reasons, {"verification"})

    def test_verified_final_answer_is_neutral_to_ordinary_message_coverage(self):
        ordinary = delivered(1)
        completion = delivered_final_answer(3)
        ordinary_events, complete = sb.rollout_deliveries(ordinary, False)
        self.assertTrue(complete)
        self.assertEqual(len(ordinary_events), 1)
        cases = [
            (completion, (), True, set()),
            (ordinary + completion, ordinary_events, True, set()),
            (ordinary + completion + delivered(5).replace(b"Message Type: MESSAGE", b"Message Type: OTHER"),
             ordinary_events, False, {"verification"}),
        ]
        for index, (records, events, verified, expected_reasons) in enumerate(cases):
            with self.subTest(index=index):
                reasons = set()
                self.assertEqual(sb.rollout_deliveries(records, False, reasons=reasons), (events, verified))
                self.assertEqual(reasons, expected_reasons)

    def test_unverified_final_answer_does_not_clear_ordinary_message_coverage(self):
        ordinary = delivered(1)
        completion = delivered_final_answer(3)
        ordinary_events, _ = sb.rollout_deliveries(ordinary, False)
        for name, invalid in [
            ("extra suffix in header", completion.replace(b"FINAL_ANSWER", b"FINAL_ANSWER_EXTRA")),
            ("extra prefix in header", completion.replace(b"Message Type:", b"Quoted Message Type:")),
            ("punctuation before header newline", completion.replace(b"FINAL_ANSWER\\n", b"FINAL_ANSWER:\\n")),
            ("non-boolean trigger", completion.replace(b'"trigger_turn":false', b'"trigger_turn":0')),
            ("ordinal gap", completion.replace(b'"ordinal":4,', b'"ordinal":5,')),
            ("missing follow-up", completion.splitlines(keepends=True)[0]),
            ("wrong content type", completion.replace(b'"input_text"', b'"output_text"')),
            ("wrong namespace", completion.replace(b'"namespace":"collaboration"', b'"namespace":"other"')),
            ("client authored", completion.replace(b'"client_authored":false', b'"client_authored":true')),
            ("inherited user record", completion.replace(b'"client_authored":false',
                                                          b'"client_authored":false,"inherited_user_message":true')),
            ("invalid event ID", completion.replace(b'"fixture_final_answer"', b'""')),
            ("empty route", completion.replace(b'"recipient":"/root/sol"', b'"recipient":""')),
            ("invalid timestamp", completion.replace(sb.iso(NOW - 2).encode(), b"invalid")),
        ]:
            with self.subTest(name=name):
                self.assertNotEqual(invalid, completion)
                reasons = set()
                self.assertEqual(sb.rollout_deliveries(ordinary + invalid, False, reasons=reasons),
                                 (ordinary_events, False))
                self.assertEqual(reasons, {"verification"})

    def test_triggering_final_answer_is_not_a_parent_assignment(self):
        completion = delivered_final_answer(BASE + 3, assignment=True)
        self.assertEqual(sb.rollout_deliveries(completion, False), ((), True))
        self.write_split(completion)
        with self.split.open("rb") as stream:
            self.assertIsNone(sb.parent_assignment(stream, self.current, "/root", "/root/sol"))
        self.write_split(delivered(BASE + 3, assignment=True))
        with self.split.open("rb") as stream:
            self.assertTrue(sb.parent_assignment(stream, self.current, "/root", "/root/sol"))

    def test_agent_message_cache_keeps_reasons_and_recovers_after_rewrite(self):
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        wrong = delivered(1).replace(b"Message Type: MESSAGE", b"Message Type: OTHER")
        good = delivered(3)
        self.write_ordinary(wrong + good)
        with patch.object(sb, "rollout_deliveries", wraps=sb.rollout_deliveries) as parse:
            for _ in range(2):
                reasons = set()
                events, evidence = self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=reasons)
                self.assertEqual((len(events), evidence, reasons), (1, "partial", {"verification"}))
            parse.assert_called_once()
            ordinary_events = events
            self.write_ordinary(delivered_final_answer(1) + good)
            for _ in range(2):
                reasons = set()
                events, evidence = self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=reasons)
                self.assertEqual((events, evidence, reasons), (ordinary_events, "available", set()))
            self.assertEqual(parse.call_count, 2)

    def test_agent_message_record_exceeding_the_tail_is_a_limit(self):
        line = record(1, "event_msg", {"type": "irrelevant", "data": "x" * sb.MESSAGE_TAIL_BYTES}, NOW - 1)
        self.write_ordinary(line)
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        for _ in range(2):
            reasons = set()
            result = self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=reasons)
            self.assertEqual(result, ([], "partial"))
            self.assertEqual(reasons, {"limited"})

    def test_agent_message_marker_cap_is_independent_of_invalid_evidence(self):
        marker, _, response = delivered(1).partition(b"\n")
        oversized = marker + b" " * 512 + b"\n"
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        for records, expected_reasons, event_count in [
            (oversized + response, {"limited"}, 0),
            (oversized.replace(b"false", b"null") + response, {"verification"}, 0),
            (oversized + response + delivered(4), {"limited", "verification"}, 1),
        ]:
            with self.subTest(reasons=expected_reasons):
                self.write_ordinary(records)
                for _ in range(2):
                    reasons = set()
                    events, evidence = self.snapshot.collect_messages(self.state, self.history, visible, NOW,
                                                                      reasons=reasons)
                    self.assertEqual(evidence, "partial")
                    self.assertEqual(reasons, expected_reasons)
                    self.assertEqual(len(events), event_count)

    def test_gapped_split_and_invalid_only_ordinary_source_are_not_healthy(self):
        self.index(self.previous)
        self.write_split(delivered(BASE + 100))
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW), ([], "unavailable"))
        self.write_ordinary(b"bad json\n")
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW), ([], "partial"))

    def test_ordinary_gap_is_partial_even_on_fast_path_and_keeps_adjacent_receipt(self):
        gap = (record(1, "event_msg", {"type": "unrelated"}, NOW - 3)
               + record(5, "event_msg", {"type": "unrelated"}, NOW - 2))
        self.assertEqual(sb.rollout_deliveries(gap, False), ((), False))
        events, complete = sb.rollout_deliveries(gap + delivered(6), False)
        self.assertEqual(len(events), 1)
        self.assertFalse(complete)

    def test_large_split_receipt_requires_current_verified_span(self):
        large = record(BASE + 3, "response_item", {"data": "x" * sb.MESSAGE_TAIL_BYTES}, NOW - 3)
        self.index(self.previous)
        self.write_split(large + delivered(BASE + 4))
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW), ([], "unavailable"))
        self.assertEqual(self.current_status(self.previous)[0]["turn_id"], TURN)
        events, evidence = self.snapshot.collect_messages(self.state, self.history, visible, NOW)
        self.assertEqual((len(events), evidence), (1, "available"))
        self.write_split(large + delivered(BASE + 104))
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW), ([], "unavailable"))

    def test_reordered_assignment_provenance_still_binds_the_parent(self):
        def reordered(line):
            row = json.loads(line)
            row["payload"] = dict(reversed(list(row["payload"].items())))
            return (json.dumps(dict(reversed(list(row.items())))) + "\n").encode()

        data = self.start + self.context + delivered(BASE + 3, assignment=True)
        self.split.write_bytes(self.header + b"".join(map(reordered, data.splitlines())))
        self.index(self.current)
        assigned, evidence = self.snapshot.assigned_turns(
            self.state, self.history, CHILD, ROOT, [self.current], [self.current])
        self.assertEqual((assigned, evidence), ({TURN}, "available"))

    def index_cross(self, owner, item, ordinal, at, raw=None):
        self.history.execute("INSERT INTO thread_items VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)",
                             (owner, item["id"], at * 1000, item["type"], raw or compact(item), ordinal, ordinal))

    def test_cross_chat_send_receipt_can_follow_long_json_field(self):
        text = "Synthetic private prompt " * 40
        send = cross_send("send_fixture", CHILD, text)
        receipt = cross_receipt(SEGMENT, ROOT, text)
        for thread, item, at in [(ROOT, send, NOW - 3), (CHILD, receipt, NOW - 2)]:
            self.assertNotIn('"send_message_to_thread"', compact(item)[:512])
            self.index_cross(thread, item, 1, at)
        events, evidence = self.snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD}, NOW)
        self.assertEqual(evidence, "available")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["sentAt"], sb.iso(NOW - 3, "milliseconds"))
        self.assertEqual(events[0]["receivedAt"], sb.iso(NOW - 2, "milliseconds"))
        self.assertNotIn("Synthetic private prompt", compact(events))

    def test_partial_native_receipt_prevents_join_only_on_its_route(self):
        text = "synthetic"
        self.index_cross(CHILD, cross_receipt(SEGMENT, ROOT, text, extra="\n"), 2, NOW - 1)
        for observed in (NOW, NOW + 1):
            reasons = set()
            self.assertEqual(self.snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD}, observed,
                                                                        reasons=reasons), ([], "partial"))
            self.assertEqual(reasons, {"verification"})
        self.index_cross(ROOT, cross_send("send_fixture", CHILD, text), 1, NOW - 3)
        self.index_cross(ROOT, cross_send("send_unaffected", PRIOR, text), 2, NOW - 3)
        self.index_cross(CHILD, cross_receipt(TURN, ROOT, text), 1, NOW - 2)
        self.index_cross(PRIOR, cross_receipt(PRIOR, ROOT, text), 1, NOW - 2)
        events, evidence = self.snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD, PRIOR}, NOW + 31)
        self.assertEqual(evidence, "partial")
        self.assertEqual([(row["sentAt"] is not None, row["receivedAt"] is not None) for row in events
                          if row["to"] == self.snapshot.alias("thread", CHILD)], [(True, False), (False, True)])
        unaffected = [row for row in events if row["to"] == self.snapshot.alias("thread", PRIOR)]
        self.assertEqual(len(unaffected), 1)
        self.assertTrue(unaffected[0]["sentAt"] and unaffected[0]["receivedAt"])

    def test_truncated_native_candidate_is_partial_and_escaped_operation_is_supported(self):
        text = "synthetic delivery"
        send, receipt = cross_send("send_fixture", CHILD, text), cross_receipt(TURN, ROOT, text)
        for owner, item in [(ROOT, send), (CHILD, receipt)]:
            escaped = compact(item).replace("send_message_to_thread", r"send\u005fmessage\u005fto\u005fthread")
            self.index_cross(owner, item, 1, NOW - 2 if owner == ROOT else NOW - 1, raw=escaped)
        self.index_cross(ROOT, dict(send, id="unrelated", tool="read_thread"), 2, NOW - 3)
        events, evidence = self.snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD}, NOW)
        self.assertEqual((len(events), evidence), (1, "available"))
        self.assertTrue(events[0]["sentAt"] and events[0]["receivedAt"])
        self.index_cross(ROOT, dict(send, id="truncated"), 3, NOW - 3, raw='{"server":"codex_app","tool":')
        events, evidence = self.snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD}, NOW)
        self.assertEqual(evidence, "partial")
        self.assertEqual([(row["sentAt"] is not None, row["receivedAt"] is not None) for row in events],
                         [(True, False), (False, True)])

    def test_conflicting_send_marks_former_and_new_routes_across_polls(self):
        roots = {ROOT, CHILD, PRIOR}
        self.index_cross(ROOT, cross_send("conflict", CHILD, "x"), 1, NOW - 5)
        self.snapshot.collect_cross_chat_messages(self.history, roots, NOW)
        self.history.execute("UPDATE thread_items SET item_json = ?, updated_at_ordinal = 2 WHERE item_id = 'conflict'",
                             (compact(cross_send("conflict", PRIOR, "y")),))
        self.index_cross(ROOT, cross_send("send_x", CHILD, "x"), 3, NOW - 4)
        self.index_cross(ROOT, cross_send("send_y", PRIOR, "y"), 4, NOW - 4)
        self.index_cross(CHILD, cross_receipt(TURN, ROOT, "x"), 1, NOW - 2)
        self.index_cross(PRIOR, cross_receipt(SEGMENT, ROOT, "y"), 1, NOW - 2)
        for observed in (NOW, NOW + 31):
            reasons = set()
            events, evidence = self.snapshot.collect_cross_chat_messages(self.history, roots, observed, reasons=reasons)
            self.assertEqual(evidence, "partial")
            self.assertEqual(reasons, {"verification"})
            self.assertEqual(len(events), 4)
            self.assertFalse(any(row["sentAt"] and row["receivedAt"] for row in events))
            self.history.execute("DELETE FROM thread_items WHERE item_id = 'conflict'")
        later = NOW + (sb.CROSS_CHAT_WINDOW_MS + sb.CROSS_CHAT_PAIR_MS) // 1000 + 1
        self.assertEqual(self.snapshot.collect_cross_chat_messages(self.history, roots, later), ([], "available"))

    def test_conflicting_receipt_marks_former_and_new_senders(self):
        roots = {ROOT, CHILD, PRIOR}
        first = cross_receipt(SEGMENT, ROOT, "x")
        self.index_cross(CHILD, first, 1, NOW - 3)
        self.snapshot.collect_cross_chat_messages(self.history, roots, NOW)
        self.history.execute("UPDATE thread_items SET item_json = ?, updated_at_ordinal = 2 WHERE item_id = ?",
                             (compact(cross_receipt(SEGMENT, PRIOR, "y")), first["id"]))
        self.index_cross(ROOT, cross_send("send_x", CHILD, "x"), 1, NOW - 4)
        self.index_cross(PRIOR, cross_send("send_y", CHILD, "y"), 1, NOW - 4)
        self.index_cross(CHILD, cross_receipt(TURN, ROOT, "x"), 3, NOW - 1)
        self.index_cross(CHILD, cross_receipt(CHILD, PRIOR, "y"), 4, NOW - 1)
        events, evidence = self.snapshot.collect_cross_chat_messages(self.history, roots, NOW)
        self.assertEqual(evidence, "partial")
        self.assertEqual(len(events), 4)
        self.assertFalse(any(row["sentAt"] and row["receivedAt"] for row in events))

    def test_full_page_retracts_pairing_when_an_identical_send_can_be_omitted(self):
        text = "synthetic duplicate"
        self.index_cross(ROOT, cross_send("send_visible", CHILD, text), 2, NOW - 2)
        self.index_cross(CHILD, cross_receipt(TURN, ROOT, text), 1, NOW - 1)
        events, evidence = self.snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD}, NOW)
        self.assertEqual((len(events), evidence), (1, "available"))
        self.index_cross(ROOT, cross_send("send_omitted", CHILD, text), 1, NOW - 3)
        self.history.executemany("INSERT INTO thread_items VALUES (?, ?, ?, 'agentMessage', '{}', ?, ?, NULL, NULL, NULL)",
                                 [(ROOT, f"ordinary_{n}", (NOW - 1) * 1000, n, n)
                                  for n in range(3, sb.CROSS_CHAT_PAGE_LIMIT + 2)])
        for snapshot in [self.snapshot, sb.Snapshot(self.snapshot.folder)]:
            reasons = set()
            events, evidence = snapshot.collect_cross_chat_messages(self.history, {ROOT, CHILD}, NOW + 1,
                                                                    reasons=reasons)
            self.assertEqual(evidence, "partial")
            self.assertEqual(reasons, {"limited"})
            self.assertEqual([(row["sentAt"] is not None, row["receivedAt"] is not None) for row in events],
                             [(True, False), (False, True)])

    def test_cross_chat_projection_distinguishes_byte_cap_bad_json_and_absent_data(self):
        self.assertEqual(self.snapshot.collect_cross_chat_messages(self.history, {ROOT}, NOW), ([], "available"))
        large_send = compact(cross_send("large", CHILD, "x" * sb.CROSS_CHAT_ITEM_BYTES))
        for ordinal, (payload, expected_reasons) in enumerate([
            (large_send, {"limited"}),
            ('{"server":"codex_app","tool":', {"verification"}),
            (None, set()),
        ], 1):
            self.history.execute("DELETE FROM thread_items")
            self.history.execute("""
                INSERT INTO thread_items VALUES (?, 'fixture', ?, 'mcpToolCall', ?, ?, ?, NULL, NULL, NULL)
            """, (ROOT, (NOW - 1) * 1000, payload, ordinal, ordinal))
            for observed in (NOW, NOW + 1):
                reasons = set()
                self.assertEqual(self.snapshot.collect_cross_chat_messages(self.history, {ROOT}, observed,
                                                                            reasons=reasons), ([], "partial"))
                self.assertEqual(reasons, expected_reasons)
        reasons = set()
        self.assertEqual(self.snapshot.collect_cross_chat_messages(self.database(), {ROOT}, NOW, reasons=reasons),
                         ([], "unavailable"))
        self.assertEqual(reasons, set())

    def test_cross_chat_retention_limit_is_reported_until_it_ages_out(self):
        for ordinal in range(1, 4):
            send = cross_send(f"send_{ordinal}", CHILD, "synthetic")
            self.index_cross(ROOT, send, ordinal, NOW - 4 + ordinal)
        with patch.object(sb, "CROSS_CHAT_RETAIN_LIMIT", 2):
            for observed in (NOW, NOW + 1):
                reasons = set()
                self.assertEqual(self.snapshot.collect_cross_chat_messages(self.history, {ROOT}, observed,
                                                                            reasons=reasons), ([], "partial"))
                self.assertEqual(reasons, {"limited"})
            later = NOW + (sb.CROSS_CHAT_WINDOW_MS + sb.CROSS_CHAT_PAIR_MS) // 1000 + 1
            reasons = set()
            self.assertEqual(self.snapshot.collect_cross_chat_messages(self.history, {ROOT}, later,
                                                                        reasons=reasons), ([], "available"))
            self.assertEqual(reasons, set())

    def test_snapshot_reasons_distinguish_wall_gaps_and_clear_on_recovery(self):
        self.index(self.current)
        large = record(BASE + 3, "response_item", {"data": "x" * sb.RESUME_SCAN_BYTES}, NOW - 3)
        self.write_split(large + delivered(BASE + 4) + self.native_activity(BASE + 6))
        for ordinal in range(1, 4):
            receipt = cross_receipt(SEGMENT, CHILD, "synthetic", extra="\n")
            self.index_cross(ROOT, receipt, ordinal, NOW - 1)
        with patch.object(sb, "CROSS_CHAT_PAGE_LIMIT", 2):
            first = self.snapshot.collect(self.state, self.history, NOW)
            self.assertEqual(first["evidence"], {
                "activity": "partial", "messages": "unavailable", "crossChatMessages": "partial",
            })
            self.assertEqual(first["evidenceReasons"], {
                "activity": ["limited"], "messages": ["limited"], "crossChatMessages": ["limited", "verification"],
            })
            self.assertNotIn("Synthetic private body", compact(first))
            self.history.execute("DELETE FROM thread_items")
            recovered = self.snapshot.collect(self.state, self.history, NOW + 1)
            self.assertEqual(recovered["evidence"], dict.fromkeys(first["evidence"], "available"))
            self.assertEqual(recovered["evidenceReasons"], dict.fromkeys(first["evidenceReasons"], []))
            self.assertEqual(len(recovered["messages"]), 1)
            self.assertNotIn("Synthetic private body", compact(recovered))
        with patch.object(sb, "NODE_LIMIT", 1):
            clipped = self.snapshot.collect(self.state, self.history, NOW + 2)
            self.assertIn("Some chats or branches are outside this snapshot", clipped["scope"])
            self.assertEqual(clipped["evidenceReasons"], recovered["evidenceReasons"])

    def test_agent_message_tail_does_not_use_a_stale_indexed_resume_anchor(self):
        self.index(self.current)
        large = record(BASE + 3, "response_item", {"data": "x" * sb.RESUME_SCAN_BYTES}, NOW - 3)
        self.write_split(large + delivered(BASE + 4))
        reasons = set()
        self.assertFalse(self.current_status(reasons=reasons)[-1])
        self.assertEqual(reasons, {"limited"})
        self.history.execute("UPDATE thread_turns SET rollout_byte_offset = rollout_byte_offset + 1")
        visible = {ROOT: (ROOT, None, 0), CHILD: (ROOT, ROOT, (NOW - 1) * 1000)}
        reasons = set()
        self.assertEqual(self.snapshot.collect_messages(self.state, self.history, visible, NOW, reasons=reasons),
                         ([], "unavailable"))
        self.assertEqual(reasons, {"verification"})

    def test_slow_snapshot_is_cached_from_completion(self):
        with patch.object(sb, "reader", self.reader), patch.object(self.snapshot, "collect", return_value={}) as collect, \
                patch.object(sb.time, "monotonic", side_effect=[1.0, 4.0, 4.1]):
            self.assertEqual(self.snapshot.read(), b"{}")
            self.assertEqual(self.snapshot.read(), b"{}")
        collect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
