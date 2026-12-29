"""The state file's log (state.py `log_name`): only what changed is written, one line a write, and a start that reads the
file and its log finds what a whole file would have held, wherever the broker was killed. Until 2026-12-25 the whole file
was written about once a second, 285 GB a day.

Run: python3 -m unittest discover -s broker/tests -p test_state_log.py
"""

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]

import broker  # noqa: E402
import state  # noqa: E402
import test_broker  # noqa: E402
import test_state  # noqa: E402

setUpModule = test_broker.setUpModule

BIG = {f"{n:064x}": {"run": str(n), "events": {"k": ["report", "d" * 64, n]}} for n in range(3000)}


class Store:
    """A store whose snapshot is `data`, and which must know when its history is lost."""

    def __init__(self, data=None):
        self.data, self.told = data if data is not None else {}, 0

    def snapshot(self, _now):
        return self.data

    def restore(self, data, _now):
        self.data = data
        return len(data)

    def lost(self, _now):
        self.told += 1


def step(rng, value, depth=0):
    """`value` with one or a few things changed in it, as JSON has them."""
    if isinstance(value, dict) and value and rng.random() < 0.8:
        out = dict(value)
        for _ in range(rng.randrange(1, 4)):
            key = rng.choice([*out, f"n{rng.randrange(40)}"]) if out else "n0"
            if key in out and rng.random() < 0.3:
                del out[key]
            else:
                out[key] = step(rng, out[key], depth + 1) if key in out else step(rng, None, depth + 1)
        return out
    if isinstance(value, list) and rng.random() < 0.8:
        return [row for row in value if rng.random() < 0.9] + [step(rng, None, depth + 1) for _ in range(rng.randrange(3))]
    return rng.choice([None, True, 1, 2.5, "x", {}, [], {"a": {"b": 1}}, [[1, "a"], [2, "b"], [3, "c"]]]) if depth < 5 else rng.random()


def raw(path):
    with open(path, "rb") as handle:
        return handle.read()


class StateLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path, self.now, self.said = os.path.join(self.dir.name, "state"), 0.0, []
        self.files = []

    def file(self, stores, where=None, log_name=state.LOG_FILE):
        for held in self.files:
            os.close(held._lock_handle)
        made = state.StateFile(where or self.path, stores, clock=lambda: 1_800_000_000.0, log=lambda **f: self.said.append(f), log_name=log_name, monotonic=lambda: self.now)
        self.assertTrue(made.acquire())
        self.files = [made]
        self.addCleanup(made._close_log)
        return made

    def read(self, where=None, log_name=state.LOG_FILE, names=("a", "b")):
        """What a start finds there now."""
        found = {name: Store() for name in names}
        self.file(found, where, log_name).load()
        return {name: store.data for name, store in found.items()}, sum(store.told for store in found.values())

    def size(self, name):
        return os.path.getsize(os.path.join(self.path, name))

    def test_every_change_is_told_and_made_again(self):
        rng, was = random.Random(5), {"a": {"x": 1}}
        for _ in range(3000):
            new = step(rng, was)
            new = new if isinstance(new, dict) else {"a": new}
            old = json.loads(json.dumps(was))
            self.assertEqual(state.changed(old, json.loads(json.dumps(state.changes(was, new)))), new)
            was = new

    def test_a_small_change_in_a_large_state_is_a_small_write(self):
        store = Store(dict(BIG))
        file = self.file({"a": store})
        self.assertTrue(file.write_once())
        whole, inode = self.size("state.json"), os.stat(file.path).st_ino
        for n in range(20):
            store.data = {**store.data, f"new{n}": {"until": n}}
            del store.data[f"{n:064x}"]
            self.assertTrue(file.write_once())
            self.assertFalse(file.write_once(), "nothing changed, nothing written")
        self.assertEqual((self.size("state.json"), os.stat(file.path).st_ino), (whole, inode), "the file was not written again")
        self.assertLess(self.size(state.LOG_FILE), 20 * 300)
        self.assertEqual(self.read(names=("a",)), ({"a": store.data}, 0))

    def test_a_list_that_loses_its_first_and_gains_at_its_end_is_not_written_whole(self):
        rows = [[f"{n:036d}", n] for n in range(2000)]
        self.assertEqual(state.changes({"r": rows}, {"r": rows[3:] + [["new", 1]]}), [[["r"], "rows", [0, 1, 2], [["new", 1]]]])

    def killed(self, tries=60):
        """A broker that writes, and at each write the file, the log before and after it, and what it held."""
        rng, stores = random.Random(9), {"a": Store({"x": {"n": 0}}), "b": Store({"rows": []})}
        file, before, seen = self.file(stores), {"a": {}, "b": {}}, []
        for n in range(tries):
            log = raw(file.log_path) if os.path.exists(file.log_path) else b""
            for store in stores.values():
                new = step(rng, store.data)
                store.data = new if isinstance(new, dict) else {"v": new}
            if not file.write_once():
                continue
            held = {name: json.loads(json.dumps(store.data)) for name, store in stores.items()}
            seen.append((raw(file.path), log, raw(file.log_path), before, held))
            before = held
        return seen

    def put(self, whole, log):
        """A folder as a killed broker left it."""
        where = os.path.join(self.dir.name, "killed")
        shutil.rmtree(where, ignore_errors=True)
        os.makedirs(where)
        for name, raw in ((state.STATE_NAME, whole), (state.LOG_FILE, log)):
            with open(os.path.join(where, name), "wb") as handle:
                handle.write(raw)
        return where

    def test_killed_at_any_byte_of_a_write_it_starts_from_the_write_before(self):
        seen = self.killed()
        self.assertGreater(len(seen), 40)
        for whole, log, after, before, held in seen[1:]:
            self.assertTrue(after.startswith(log))
            for end in {len(log), len(log) + 1, (len(log) + len(after)) // 2, len(after) - 1}:
                self.assertEqual(self.read(self.put(whole, after[:end])), (before, 0), "a line cut off was never said to be kept")
            self.assertEqual(self.read(self.put(whole, after)), (held, 0))

    def test_the_log_of_an_older_file_is_never_read_onto_a_newer(self):
        stores = {"a": Store({"spent": 1}), "b": Store()}
        file = self.file(stores)
        file.write_once()
        stores["a"].data = {"spent": 2}
        file.write_once()
        old = raw(file.log_path)
        self.now, stores["a"].data = 601.0, {"other": 3}
        file.write_once()
        new = raw(file.path)
        for log in (old, b"", b'{"lo', raw(file.log_path)):
            self.assertEqual(self.read(self.put(new, log)), ({"a": {"other": 3}, "b": {}}, 0), "killed between the file and its new log")

    def test_a_line_spoiled_in_the_middle_is_said_and_told(self):
        whole, _log, after, _before, _held = self.killed()[5]
        lines = after.split(b"\n")
        for bad in (b"{", b'[[["a","not","there"],"gone"]]', b'[[["a"],"other",1]]', b"\0" * 50):
            self.said.clear()
            _found, told = self.read(self.put(whole, b"\n".join([*lines[:2], bad, *lines[3:]])))
            self.assertEqual(told, 2, bad)
            self.assertEqual([(f["result"], f["line"]) for f in self.said if f["result"] == "log_unreadable"], [("log_unreadable", 1)])

    def test_the_whole_file_after_ten_minutes_or_a_large_log_and_at_a_stop(self):
        store = Store(dict(BIG))
        file = self.file({"a": store})
        file.write_once()
        def written(n):
            was = os.stat(file.path).st_ino, self.size("state.json")
            store.data = {**store.data, f"n{n}": n}
            self.assertTrue(file.write_once())
            return (os.stat(file.path).st_ino, self.size("state.json")) != was
        self.assertFalse(written(1))
        self.now = 599.0
        self.assertFalse(written(2))
        self.now = 600.0
        self.assertTrue(written(3))
        self.assertFalse(written(4))
        with mock.patch.object(state, "LOG_MOST_BYTES", 10):
            self.assertTrue(written(5))
        self.assertFalse(written(6))
        self.assertNotIn("n6", self.read(names=("a",), log_name=None)[0]["a"], "in the log alone")
        file = self.file({"a": store})
        file.load()
        self.assertTrue(file.flush())
        self.assertEqual(self.read(names=("a",), log_name=None)[0]["a"], store.data, "a broker that knows no log starts from all of it")

    def test_an_older_brokers_file_and_a_log_left_behind(self):
        store = Store({"spent": 1})
        file = self.file({"a": store, "b": Store()})
        file.write_once()
        store.data = {"spent": 2}
        file.write_once()
        older = {"a": Store(), "b": Store()}
        self.file(older, log_name=None).load()
        older["a"].data = {"spent": 9}
        self.files[0].write_once()
        self.assertEqual(self.read(), ({"a": {"spent": 9}, "b": {}}, 0), "the older broker's file names no log")

    def test_a_write_that_failed_is_not_called_kept_and_the_next_is_a_whole_one(self):
        store = Store({"n": 0})
        file = self.file({"a": store})
        file.write_once()
        real = os.write
        def half(handle, raw):
            real(handle, bytes(raw)[:7])
            raise OSError(28, "no space left")
        for ask in (file.durable, file.save):
            store.data = {"n": store.data["n"] + 1}
            with mock.patch.object(os, "write", half):
                self.assertFalse(ask())
            store.data = {"n": store.data["n"] - 1}
            self.assertTrue(ask(), "as it was before is written too: the disk may hold the other")
            store.data = {"n": store.data["n"] + 1}
            self.assertTrue(ask())
            self.assertEqual(json.loads(raw(file.log_path).split(b"\n")[-2]), [[["a", "n"], "set", store.data["n"]]])

    def test_what_is_written_is_never_longer_than_a_start_reads(self):
        """At the limit to the byte, with many stores (their names count too): written and read. One byte over: not written, by a line neither, and said."""
        stores = {f"store{n}": Store({"n": n}) for n in range(60)}
        file = self.file(stores)
        file.write_once()
        size = self.size("state.json")
        file._max_bytes = size + 10
        for letter, later in (("x", 1), ("y", 601)):                # by a line, then in a whole file
            stores["store0"].data = {"n": 0, "t": letter * (10 - len(',"t":""'))}
            self.now += later
            self.assertTrue(file.durable(), "at the limit")
            stores["store0"].data = {"n": 0, "t": letter * (11 - len(',"t":""'))}
            self.said.clear()
            on_disk = raw(file.path), raw(file.log_path)
            self.assertFalse(file.durable(), "one byte over")
            self.assertEqual([(f["result"], f["bytes"], f["limit"]) for f in self.said], [("too_large", size + 11, size + 10)])
            self.assertEqual((raw(file.path), raw(file.log_path)), on_disk)
        self.assertEqual(self.size("state.json"), size + 10)
        found = {name: Store() for name in stores}
        again = self.file(found)
        again._max_bytes = size + 10
        self.assertEqual(len(again.load()), 60)
        self.assertEqual((found["store0"].data, found["store59"].data, found["store0"].told), ({"n": 0, "t": "y" * 3}, {"n": 59}, 0))

    def test_a_store_that_goes_on_changing_what_it_gave_is_still_written(self):
        """What was read of the last write is this module's own: a snapshot may hold what its store changes in place."""
        store = Store({"held": {"events": [1, 2, 3], "reads": 0}, "other": 1})
        file = self.file({"a": store})
        file.write_once()
        for n in range(5):
            store.data["held"]["reads"] += 1
            store.data["held"]["events"].append(f"e{n}")
            self.assertTrue(file.write_once())
            last = json.loads(raw(file.log_path).split(b"\n")[-2])
            self.assertEqual(last, [[["a", "held", "events"], "rows", [], [f"e{n}"]], [["a", "held", "reads"], "set", n + 1]])
        self.assertEqual(self.read(names=("a",)), ({"a": store.data}, 0))

    def test_a_folder_with_no_room_for_a_log_is_written_whole_as_before(self):
        store = Store({"n": 0})
        os.makedirs(os.path.join(self.path, state.LOG_FILE))
        file = self.file({"a": store})
        for n in range(3):
            store.data = {"n": n}
            self.assertTrue(file.durable())
            self.assertEqual(json.loads(raw(file.path))["stores"], {"a": {"n": n}})
        self.assertIn("log_off", [f["result"] for f in self.said])

    def test_what_a_killed_broker_said_it_kept_is_there(self):
        """A process of its own that says each number once `save` says it is kept, killed in the middle of its work."""
        code = ("import sys; sys.path[:0] = sys.argv[2:]\nimport state, test_state_log as t\n"
                "s = t.Store(dict(t.BIG)); f = state.StateFile(sys.argv[1], {'a': s}, log_name=state.LOG_FILE); f.acquire()\n"
                "state.LOG_MOST_BYTES = 400\n"
                "for n in range(10 ** 6):\n    s.data = {**s.data, 'n': n}\n    if f.save(): print(n, flush=True)\n")
        for turn in range(4):
            where = os.path.join(self.dir.name, f"own{turn}")
            child = subprocess.Popen([sys.executable, "-c", code, where, os.path.dirname(HERE), HERE], stdout=subprocess.PIPE, text=True)
            try:
                said = [int(child.stdout.readline()) for _ in range(30 + turn)][-1]
            finally:
                child.kill()
                rest = child.communicate()[0].split()
            said = int(rest[-1]) if rest else said
            found, told = self.read(where, names=("a",))
            self.assertIn(found["a"]["n"], (said, said + 1))
            self.assertEqual((len(found["a"]), told), (len(BIG) + 1, 0))


class TheBroker(test_broker.Case):
    def test_the_log_holds_no_ticket_grant_or_token_and_gives_the_same_back(self):
        with tempfile.TemporaryDirectory() as where:
            held = test_state.stores()
            file = state.StateFile(where, held, clock=lambda: test_state.NOW, log_name=state.LOG_FILE)
            self.assertTrue(file.acquire() and file.write_once())
            values = [*test_state.fill(held).values(), test_state.MINTED, test_state.REAL_TOKEN, "SECRET-SOUNDING"]
            self.assertTrue(file.write_once())
            text = raw(file.log_path).decode()
            self.assertGreater(len(text), 1000)
            self.assertEqual([value for value in values if value in text], [])
            whole = file.snapshot()
            file._close_log()
            os.close(file._lock_handle)
            again = state.StateFile(where, test_state.stores(), clock=lambda: test_state.NOW, log_name=state.LOG_FILE)
            self.assertTrue(again.acquire())
            again.load()
            self.assertEqual(again.snapshot(), whole)
            os.close(again._lock_handle)

    def test_its_state_file_has_a_log_and_its_texts_file_none(self):
        with tempfile.TemporaryDirectory() as where:
            self.assertEqual(os.path.basename(broker.state_file(self.broker, where).log_path), "state.log")
            self.assertIsNone(broker.texts_file(self.broker, where).log_path)


if __name__ == "__main__":
    unittest.main()
