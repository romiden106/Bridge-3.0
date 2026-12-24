"""Persistent per-device delivery metadata. Files stay in the user's Drops folders."""
from __future__ import annotations
import sqlite3
from contextlib import contextmanager
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

class TransferLedger:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS transfers (
              id TEXT PRIMARY KEY, direction TEXT NOT NULL, name TEXT NOT NULL,
              owner TEXT NOT NULL, size INTEGER NOT NULL, created INTEGER NOT NULL,
              UNIQUE(direction,name));
            CREATE TABLE IF NOT EXISTS recipients (
              transfer_id TEXT NOT NULL, device_id TEXT NOT NULL, ack INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(transfer_id,device_id),
              FOREIGN KEY(transfer_id) REFERENCES transfers(id) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS notes(device_id TEXT PRIMARY KEY, text TEXT NOT NULL, revision INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS queue_by_device ON recipients(device_id,ack);
            """)
    @contextmanager
    def _db(self):
        db = sqlite3.connect(str(self.path),timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()
    def record(self, direction, name, owner, size, recipients=()):
        tid = uuid.uuid4().hex
        with self.lock, self._db() as db:
            db.execute("DELETE FROM transfers WHERE direction=? AND name=?",(direction,name))
            db.execute("INSERT INTO transfers VALUES (?,?,?,?,?,?)",(tid,direction,name,owner,size,int(time.time())))
            db.executemany("INSERT INTO recipients(transfer_id,device_id) VALUES (?,?)",
                           [(tid,d) for d in set(recipients)])
        return tid
    def lookup(self, direction, name):
        with self._db() as db:
            row = db.execute("SELECT * FROM transfers WHERE direction=? AND name=?",(direction,name)).fetchone()
            if not row: return None
            item = dict(row)
            item["recipients"] = [dict(r) for r in db.execute("SELECT device_id,ack FROM recipients WHERE transfer_id=?",(item["id"],))]
            return item
    def allowed(self, direction, name, device):
        item = self.lookup(direction,name)
        if not item: return False # Old/unrouted files are local-only.
        return item["owner"] == device if direction=="from_phone" else any(r["device_id"]==device for r in item["recipients"])
    def visible_names(self, direction, device):
        with self._db() as db:
            if direction=="from_phone":
                rows=db.execute("SELECT name FROM transfers WHERE direction=? AND owner=?",(direction,device))
            else:
                rows=db.execute("SELECT t.name FROM transfers t JOIN recipients r ON t.id=r.transfer_id WHERE t.direction=? AND r.device_id=?",(direction,device))
            return {r[0] for r in rows}
    def pending(self, device, limit=200):
        with self._db() as db:
            rows=db.execute("""SELECT t.* FROM transfers t JOIN recipients r ON t.id=r.transfer_id
                WHERE r.device_id=? AND r.ack=0 AND t.direction='to_phone' ORDER BY t.created,t.id LIMIT ?""",(device,limit))
            return [self.event(dict(r)) for r in rows]
    @staticmethod
    def event(row):
        return {"transfer_id":row["id"], "direction":row["direction"], "filename":row["name"],
                "size":row["size"], "url":"/api/download/"+row["direction"]+"/"+urllib.parse.quote(row["name"],safe="")}
    def ack(self, device, tid):
        with self.lock, self._db() as db:
            return bool(db.execute("UPDATE recipients SET ack=? WHERE transfer_id=? AND device_id=?",(int(time.time()),tid,device)).rowcount)
    def delete(self, direction, name):
        with self.lock, self._db() as db:
            db.execute("DELETE FROM transfers WHERE direction=? AND name=?",(direction,name))
    def revoke(self, device):
        with self.lock,self._db() as db:
            db.execute("DELETE FROM recipients WHERE device_id=?",(device,))
            db.execute("DELETE FROM notes WHERE device_id=?",(device,))

    def note(self, device):
        with self._db() as db:
            r=db.execute("SELECT text,revision FROM notes WHERE device_id=?",(device,)).fetchone()
            return dict(r) if r else {"text":"","revision":0}
    def save_note(self, device, text, revision):
        with self.lock,self._db() as db:
            row=db.execute("SELECT text,revision FROM notes WHERE device_id=?",(device,)).fetchone()
            current=dict(row) if row else {"text":"","revision":0}
            if current["revision"]!=revision:return False,current
            db.execute("INSERT INTO notes(device_id,text,revision) VALUES(?,?,?) ON CONFLICT(device_id) DO UPDATE SET text=excluded.text,revision=excluded.revision",(device,text,revision+1))
            return True,{"text":text,"revision":revision+1}
