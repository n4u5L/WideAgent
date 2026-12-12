"""Executable design checks, not a server. One account, tree S, approval K at pts 45."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier


SCHEMA = """
CREATE TABLE stream(scope TEXT PRIMARY KEY, epoch INTEGER, floor INTEGER, head INTEGER,
                    CHECK (0 <= floor AND floor <= head));
CREATE TABLE changes(scope TEXT, epoch INTEGER, pts INTEGER, body TEXT,
                     PRIMARY KEY(scope, epoch, pts)) WITHOUT ROWID;
CREATE TABLE approval(tree TEXT, id TEXT PRIMARY KEY, version INTEGER, state TEXT);
CREATE INDEX pending ON approval(tree, id) WHERE state='pending';
CREATE TABLE directory(tree TEXT PRIMARY KEY, pending_count INTEGER, source_pts INTEGER);
CREATE TABLE receipt(intent TEXT PRIMARY KEY, answer TEXT, pts INTEGER);
CREATE TABLE job(execution_id TEXT PRIMARY KEY, state TEXT, attempt INTEGER DEFAULT 0,
                 lease_until INTEGER, cancelled INTEGER DEFAULT 0);

INSERT INTO stream VALUES ('S',1,44,45), ('public',1,9,9);
INSERT INTO changes VALUES ('S',1,45,'C finished');
INSERT INTO approval VALUES ('S','K',1,'pending');
INSERT INTO directory VALUES ('S',1,44);
"""


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, cached_statements=0)
    db.execute('PRAGMA synchronous=FULL')
    return db


def append(db, scope, body):
    db.execute('UPDATE stream SET head=head+1 WHERE scope=?', (scope,))
    db.execute('INSERT INTO changes SELECT scope,epoch,head,? FROM stream WHERE scope=?',
               (body, scope))
    return db.execute('SELECT head FROM stream WHERE scope=?', (scope,)).fetchone()[0]


def resolve(db, intent, answer, crash=None):
    # Only K v1 is in scope, so the answer is the sole variable part of the fingerprint.
    with db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT answer,pts FROM receipt WHERE intent=?', (intent,)).fetchone()
        if old:
            if old[0] != answer:
                raise ValueError('IDEMPOTENCY_CONFLICT')
            return old[1]
        changed = db.execute("""UPDATE approval SET state=? WHERE id='K' AND version=1
                                AND state='pending'""", (answer,))
        if not changed.rowcount:
            return 'ALREADY_RESOLVED'
        pts = append(db, 'S', answer)
        db.execute("UPDATE directory SET pending_count=0, source_pts=? WHERE tree='S'", (pts,))
        append(db, 'public', 'S pending=0')
        if answer == 'approve':
            db.execute("INSERT INTO job(execution_id,state) VALUES ('K:1','ready')")
        db.execute('INSERT INTO receipt VALUES (?,?,?)', (intent, answer, pts))
        if crash == 'before':
            os._exit(41)
    if crash == 'after':
        os._exit(42)
    return pts


def claim(db, now):
    # A test clock makes both sides of the lease boundary deterministic.
    return db.execute("""UPDATE job SET state='claimed', attempt=attempt+1, lease_until=?
                         WHERE execution_id='K:1' AND cancelled=0
                         AND (state='ready' OR (state='claimed' AND lease_until<=?))
                         RETURNING attempt""", (now + 10, now)).fetchone()


def permit_dispatch(db, attempt, now):
    return db.execute("""UPDATE job SET state='dispatching'
                         WHERE execution_id='K:1' AND state='claimed' AND cancelled=0
                         AND attempt=? AND lease_until>?""", (attempt, now)).rowcount == 1


def difference(db, after, until, limit, *, epoch=1, budget=1000, scope='S'):
    # The response models only the pending IDs or page positions, not the wire schema.
    with db:
        db.execute('BEGIN')
        current, floor, head = db.execute(
            'SELECT epoch,floor,head FROM stream WHERE scope=?', (scope,)).fetchone()
        if epoch != current:
            raise ValueError('EPOCH_CHANGED')
        if not 0 <= after <= until <= head or limit <= 0:
            raise ValueError('INVALID_RANGE')
        if after == until:
            return 'empty', after, []
        if after < floor or until - after > budget:
            if scope == 'public':
                return 'differenceTooLong', head, []
            rows = db.execute("SELECT id FROM approval WHERE tree='S' AND state='pending'")
            return 'rebuild', head, [row[0] for row in rows]
        end = min(after + limit, until)
        rows = db.execute("""SELECT pts FROM changes WHERE scope=? AND epoch=?
                             AND pts>? AND pts<=? ORDER BY pts""", (scope, epoch, after, end))
        positions = [row[0] for row in rows]
        if positions != list(range(after + 1, end + 1)):
            raise RuntimeError('LOG_INCONSISTENT')
        return 'final' if end == until else 'slice', end, positions


class ServerChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'model.db'
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            db.executescript(SCHEMA)

    def test_large_gap_does_not_read_changes(self):
        with closing(connect(self.path)) as db:
            db.executescript("""
                BEGIN IMMEDIATE;
                WITH RECURSIVE n(i) AS (VALUES(46) UNION ALL SELECT i+1 FROM n WHERE i<300045)
                  INSERT INTO changes SELECT 'S',1,i,'other' FROM n;
                UPDATE stream SET head=300045 WHERE scope='S';
                COMMIT;
            """)
            self.assertEqual(db.execute('SELECT count(*) FROM changes').fetchone(), (300001,))

            def deny_log(action, table, column, database, source):
                if action == sqlite3.SQLITE_READ and table == 'changes':
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(deny_log)
            self.assertEqual(difference(db, 45, 300045, 100), ('rebuild', 300045, ['K']))
            db.set_authorizer(None)
            resolve(db, 'web', 'approve')
            self.assertEqual(difference(db, 300045, 300046, 100), ('final', 300046, [300046]))

    def test_page_boundary_and_pruning(self):
        with closing(connect(self.path)) as db:
            resolve(db, 'web', 'approve')
            self.assertEqual(difference(db, 44, 46, 1, budget=2), ('slice', 45, [45]))
            with db:
                db.execute('BEGIN IMMEDIATE')
                append(db, 'S', 'later')
            self.assertEqual(difference(db, 45, 46, 1), ('final', 46, [46]))
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("DELETE FROM changes WHERE scope='S' AND pts<=46")
                db.execute("UPDATE stream SET floor=46 WHERE scope='S'")
            self.assertEqual(difference(db, 45, 46, 1), ('rebuild', 47, []))
            self.assertEqual(difference(db, 46, 47, 1), ('final', 47, [47]))
            self.assertEqual(resolve(db, 'web', 'approve'), 46)
            with self.assertRaisesRegex(ValueError, 'IDEMPOTENCY_CONFLICT'):
                resolve(db, 'web', 'reject')

    def test_independent_budgets(self):
        with closing(connect(self.path)) as db:
            resolve(db, 'web', 'approve')
            with db:
                db.execute('BEGIN IMMEDIATE')
                append(db, 'public', 'other tree')
            self.assertEqual(difference(db, 9, 11, 1, scope='public', budget=1),
                             ('differenceTooLong', 11, []))
            self.assertEqual(difference(db, 44, 46, 1, budget=2), ('slice', 45, [45]))

    def test_invalid_requests_and_holes(self):
        with closing(connect(self.path)) as db:
            self.assertEqual(difference(db, 45, 45, 1), ('empty', 45, []))
            for args in [(45, 46, 1), (45, 44, 1), (44, 45, 0)]:
                with self.assertRaisesRegex(ValueError, 'INVALID_RANGE'):
                    difference(db, *args)
            with self.assertRaisesRegex(ValueError, 'EPOCH_CHANGED'):
                difference(db, 44, 45, 1, epoch=0)
            db.execute('DELETE FROM changes')
            with self.assertRaisesRegex(RuntimeError, 'LOG_INCONSISTENT'):
                difference(db, 44, 45, 1)

    def test_reader_sees_one_snapshot(self):
        with closing(connect(self.path)) as reader, closing(connect(self.path)) as writer:
            with reader:
                reader.execute('BEGIN')
                head = reader.execute("SELECT head FROM stream WHERE scope='S'").fetchone()
                resolve(writer, 'web', 'approve')
                state = reader.execute('SELECT state FROM approval').fetchone()
                self.assertEqual((head, state), ((45,), ('pending',)))
            self.assertEqual(difference(reader, 45, 46, 1), ('final', 46, [46]))

    def test_two_writers(self):
        gate = Barrier(2, timeout=10)

        def respond(answer):
            with closing(connect(self.path)) as db:
                gate.wait()
                return resolve(db, 'intent-' + answer, answer)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(respond, ['approve', 'reject']))
        self.assertCountEqual(results, [46, 'ALREADY_RESOLVED'])
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM job').fetchone()[0],
                             int(results[0] == 46))
            self.assertEqual(db.execute('SELECT count(*) FROM receipt').fetchone(), (1,))

    def test_exit_at_commit(self):
        for phase, code in [('before', 41), ('after', 42)]:
            child = subprocess.run([sys.executable, __file__, '--exit-at', phase, self.path],
                                   timeout=20, check=False)
            self.assertEqual(child.returncode, code)
            with closing(connect(self.path)) as db:
                committed = int(phase == 'after')
                self.assertEqual(dict(db.execute('SELECT scope,head FROM stream')),
                                 {'S': 45 + committed, 'public': 9 + committed})
                self.assertEqual(db.execute('SELECT pending_count FROM directory').fetchone(),
                                 (1 - committed,))
                self.assertEqual(db.execute('SELECT count(*) FROM changes').fetchone(),
                                 (1 + 2 * committed,))
                for table in ('job', 'receipt'):
                    self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone(),
                                     (committed,))
                if committed:
                    self.assertEqual(resolve(db, 'web', 'approve'), 46)
                    self.assertEqual(db.execute('SELECT execution_id,state FROM job').fetchall(),
                                     [('K:1', 'ready')])

    def test_dispatch_boundary(self):
        with closing(connect(self.path)) as db:
            resolve(db, 'web', 'approve')
            self.assertEqual(claim(db, 0), (1,))
            self.assertIsNone(claim(db, 9))
            self.assertFalse(permit_dispatch(db, 1, 10))
        with closing(connect(self.path)) as db:
            self.assertEqual(claim(db, 10), (2,))
            self.assertFalse(permit_dispatch(db, 1, 11))
            self.assertTrue(permit_dispatch(db, 2, 11))
            self.assertFalse(permit_dispatch(db, 2, 11))
        # The process may have stopped either side of the actual external call.
        with closing(connect(self.path)) as db:
            self.assertIsNone(claim(db, 21))
            self.assertEqual(db.execute('SELECT state FROM job').fetchone(), ('dispatching',))

    def test_cancel_before_dispatch(self):
        with closing(connect(self.path)) as db:
            resolve(db, 'web', 'approve')
            self.assertEqual(claim(db, 0), (1,))
            db.execute('UPDATE job SET cancelled=1')
            self.assertFalse(permit_dispatch(db, 1, 1))
            self.assertIsNone(claim(db, 11))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--exit-at']:
        resolve(connect(sys.argv[3]), 'web', 'approve', crash=sys.argv[2])
    else:
        unittest.main()
