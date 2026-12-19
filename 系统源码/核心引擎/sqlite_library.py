"""Canonical local storage for the desktop workspace."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections import OrderedDict
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path

from desktop_state import atomic_bytes
from project_privacy import dump_record, load_record, protect_json
from secret_redaction import redact_text, redaction_generation
from workbench import sync_checkpoint_revision, CountedChapterBody, Library, Problem, count, manuscript_complete, now, planned_count, stats
from story_state import indexed_records, sync_serial_state
import revision_lessons as lessons
import plot_integrity as plot


SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    updated TEXT NOT NULL,
    payload TEXT NOT NULL,
    summary TEXT NOT NULL,
    deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS chapters (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    uid TEXT NOT NULL,
    position INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, uid)
);
CREATE INDEX IF NOT EXISTS chapters_in_order ON chapters(project_id, position);
CREATE TABLE IF NOT EXISTS task_checkpoints (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chapter_artifact_archive (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_progress (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS editor_drafts (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS story_index (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    basis TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS story_records (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    entity TEXT NOT NULL,
    attribute TEXT NOT NULL,
    kind TEXT NOT NULL,
    from_chapter INTEGER NOT NULL,
    until_chapter INTEGER,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, ordinal)
);
CREATE INDEX IF NOT EXISTS story_records_lookup
    ON story_records(project_id, entity, attribute, from_chapter, until_chapter);
CREATE TABLE IF NOT EXISTS revision_lessons (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_uid TEXT NOT NULL,
    genre TEXT NOT NULL,
    category TEXT NOT NULL,
    PRIMARY KEY (project_id, chapter_uid, category)
);
CREATE INDEX IF NOT EXISTS revision_lessons_genre ON revision_lessons(genre, category);
"""


def encode(value):
    return dump_record(value)[0]


_HISTORY = "chapter_artifact_history"
_BODY_COUNT = "_stored_body_word_count_v1"


def _load_chapter(payload):
    safe = protect_json(payload)
    chapter = load_record(safe)
    stored = chapter.pop(_BODY_COUNT, None)
    if safe != payload or type(stored) is not int or not 0 <= stored <= len(chapter["body"]):
        stored = None
    chapter["body"] = CountedChapterBody(chapter["body"], stored, stored=stored is not None)
    return chapter


def _encode_chapter(chapter):
    raw_body = chapter["body"]
    base = {k: v for k, v in chapter.items() if k != _BODY_COUNT}
    word_count = count(raw_body)
    serialized, clean = dump_record(base | {_BODY_COUNT: word_count})
    if clean["body"] != raw_body:
        word_count = count(clean["body"])
        clean[_BODY_COUNT] = word_count
        serialized, clean = dump_record(clean)
    clean.pop(_BODY_COUNT, None)
    clean["body"] = CountedChapterBody(clean["body"], word_count, stored=True)
    return serialized, clean


class SqliteLibrary(Library):
    """The workbench's project API, with chapter and task writes in one transaction."""

    def __init__(self, database):
        self.database = Path(database).resolve()
        super().__init__(self.database.parent / f".{self.database.stem}.locks")
        self._snapshots = OrderedDict()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(self._connect()) as db, db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2):
                    raise Problem("这个作品数据库版本高于当前程序支持的版本。")
                if version == 1:
                    self._backup_previous_schema(db)
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(SCHEMA)
                columns = {row[1] for row in db.execute("PRAGMA table_info(projects)")}
                if "deleted_at" not in columns:
                    db.execute("ALTER TABLE projects ADD COLUMN deleted_at TEXT")
                if version < 2:
                    db.execute("PRAGMA user_version = 2")
                for pid, in db.execute("""SELECT id FROM projects LEFT JOIN project_progress
                        ON project_id=id WHERE deleted_at IS NULL
                        AND (project_id IS NULL OR project_progress.revision<>projects.revision)""").fetchall():
                    self._write_progress(db, self._read(db, pid))
        except sqlite3.Error as exc:
            raise Problem(f"无法打开作品数据库：{exc}") from exc

    def _backup_previous_schema(self, db):
        backup = self.database.with_suffix(".schema1.sqlite3")
        if backup.exists():
            return
        temporary = backup.with_name(f".{backup.name}.{uuid.uuid4().hex}.tmp")
        try:
            # Sanitize before the first disk write, including deleted cells in old SQLite pages.
            with closing(sqlite3.connect(":memory:")) as snapshot:
                db.backup(snapshot)
                snapshot.execute("PRAGMA temp_store=MEMORY")
                snapshot.execute("PRAGMA secure_delete=ON")
                for table, columns in {
                    "projects": ("payload", "summary"), "chapters": ("payload",),
                    "task_checkpoints": ("payload",), "editor_drafts": ("payload",),
                    "story_records": ("payload", "entity", "attribute")
                }.items():
                    present = {r[1] for r in snapshot.execute("SELECT * FROM pragma_table_info(?)", (table,))}
                    for column in columns:
                        if column not in present:
                            continue
                        for rid, value in snapshot.execute(f"SELECT rowid,{column} FROM {table}"):
                            if not isinstance(value, str):
                                continue
                            clean = protect_json(value) if column in ("payload", "summary") else redact_text(value)
                            if clean != value:
                                snapshot.execute(f"UPDATE {table} SET {column}=? WHERE rowid=?", (clean, rid))
                snapshot.commit()
                snapshot.execute("VACUUM")
                with closing(sqlite3.connect(temporary)) as destination:
                    snapshot.backup(destination)
            temporary.replace(backup)
        finally:
            temporary.unlink(missing_ok=True)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=5.0)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        return db

    @contextmanager
    def _transaction(self, *, write=False):
        with self.lock:
            try:
                with closing(self._connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
            except sqlite3.Error as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 0xff
                if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise Problem("作品数据库正被另一个窗口占用，请重试。") from exc
                raise Problem(f"作品数据库操作失败：{exc}") from exc

    @staticmethod
    def _metadata(db, pid, *, history=True):
        row = db.execute("SELECT payload, deleted_at FROM projects WHERE id = ?", (pid,)).fetchone()
        if row is None:
            raise Problem("没有找到这个项目。")
        if row[1] is not None:
            raise Problem("作品已移到最近删除，请先恢复。")
        p = load_record(row[0])
        p.pop("chapters", None)
        if history:
            cold = db.execute("SELECT payload FROM chapter_artifact_archive WHERE project_id=?", (pid,)).fetchone()
            if cold is not None:
                p[_HISTORY] = load_record(cold[0])
        else:
            p.pop(_HISTORY, None)
        task = db.execute("SELECT payload FROM task_checkpoints WHERE project_id = ?", (pid,)).fetchone()
        if task is not None:
            p["task_checkpoint"] = load_record(task[0])
        return p

    @staticmethod
    def _read(db, pid):
        p = SqliteLibrary._metadata(db, pid)
        p["chapters"] = [_load_chapter(payload) for (payload,) in db.execute(
            "SELECT payload FROM chapters WHERE project_id = ? ORDER BY position", (pid,))]
        return p

    def read_metadata(self, pid):
        self.file(pid)
        with self._transaction() as db:
            return self._metadata(db, pid)

    def read_checkpoint_metadata(self, pid):
        self.file(pid)
        with self._transaction() as db:
            return self._metadata(db, pid, history=False)

    def read_chapter(self, pid, number=None, *, uid=None):
        self.file(pid)
        with self._transaction() as db:
            self._active_revision(db, pid)
            if uid is not None:
                row = db.execute("SELECT payload FROM chapters WHERE project_id=? AND uid=?", (pid, uid)).fetchone()
            elif type(number) is int and number >= 1:
                row = db.execute("""SELECT payload FROM chapters INDEXED BY chapters_in_order
                                    WHERE project_id=? AND position=?""", (pid, number - 1)).fetchone()
            else:
                row = None
            if row is None:
                raise Problem("章节目录变了，请重新打开作品。")
            return _load_chapter(row[0])

    @staticmethod
    def _active_revision(db, pid):
        row = db.execute("SELECT revision, deleted_at FROM projects WHERE id=?", (pid,)).fetchone()
        if row is None:
            raise Problem("没有找到这个项目。")
        if row[1] is not None:
            raise Problem("作品已移到最近删除，请先恢复。")
        return row[0]

    @staticmethod
    def _write_progress(db, p, book_stats=None):
        value = {
            "progress": (stats(p) if book_stats is None else book_stats) | {"planned": planned_count(p)},
            "body_complete": manuscript_complete(p),
            "chapters": [{key: c[key] for key in ("number", "uid", "title", "status")} |
                         {"written": bool(c["body"].strip()), "planned": bool(c["outline"].strip())}
                         for c in p["chapters"]],
        }
        db.execute("""INSERT INTO project_progress VALUES (?, ?, ?)
                      ON CONFLICT(project_id) DO UPDATE SET revision=excluded.revision, payload=excluded.payload
                      WHERE project_progress.revision<>excluded.revision OR project_progress.payload<>excluded.payload""",
                   (p["id"], p["revision"], encode(value)))
        return value

    def read_progress(self, pid):
        """Read the persisted progress projection and task, without opening chapter rows."""
        self.file(pid)
        with self._transaction() as db:
            revision = self._active_revision(db, pid)
            row = db.execute("SELECT payload FROM project_progress WHERE project_id=? AND revision=?",
                             (pid, revision)).fetchone()
            if row:
                task = db.execute("SELECT payload FROM task_checkpoints WHERE project_id=?", (pid,)).fetchone()
                flags = db.execute("""SELECT json_extract(payload,'$.work_type'),
                                             json_type(payload,'$.delivery'),
                                             json_extract(payload,'$.chapter_artifact.length_redraft.state')
                                      FROM projects WHERE id=?""", (pid,)).fetchone()
                return load_record(row[0]) | {"id": pid, "revision": revision,
                    "task_checkpoint": load_record(task[0]) if task else None,
                    "work_type": flags[0], "has_delivery": flags[1] not in (None, "null"),
                    "length_redraft_state": flags[2]}
        # An older executable may have saved the project after this instance opened.
        with self._transaction(write=True) as db:
            self._write_progress(db, self._read(db, pid))
        return self.read_progress(pid)

    def _remember(self, snapshot):
        if snapshot.get("task_checkpoint") is None:
            snapshot.pop("task_checkpoint", None)
        self._snapshots[snapshot["id"]] = (redaction_generation(), snapshot)
        self._snapshots.move_to_end(snapshot["id"])
        if len(self._snapshots) > 4:
            self._snapshots.popitem(last=False)

    def _snapshot(self, pid, revision):
        entry = self._snapshots.get(pid)
        if entry and entry[0] == redaction_generation() and entry[1]["revision"] == revision:
            self._snapshots.move_to_end(pid)
            return entry[1]
        return None

    def read(self, pid):
        self.file(pid)
        with self._transaction() as db:
            revision = self._active_revision(db, pid)
            cached = self._snapshot(pid, revision)
            if cached is not None:
                return deepcopy(cached)
            project = self._read(db, pid)
            self._remember(deepcopy(project))
            return project

    @staticmethod
    def _story_index_basis(p):
        chapters=p["chapters"]
        last=next((i for i,c in reversed(list(enumerate(chapters,1))) if c.get("plot_audit")),0)
        if not last:
            return last, ""
        repairs_ready=(p.get("edit_revision") or {}).get("status")!="pending"
        genre=lessons.genre_key(p)
        basis=plot.sig(plot.packed([plot.plan_hash(p,last),plot.dependency_hash(p,last+1),genre,repairs_ready]))
        return last, basis

    @staticmethod
    def _index_story(db,p):
        last, basis=SqliteLibrary._story_index_basis(p)
        previous=db.execute("SELECT basis FROM story_index WHERE project_id=?",(p["id"],)).fetchone()
        if previous and previous[0]==basis:
            return
        chapters=p["chapters"]
        genre=lessons.genre_key(p)
        repairs_ready=(p.get("edit_revision") or {}).get("status")!="pending"
        db.execute("DELETE FROM story_records WHERE project_id=?",(p["id"],))
        db.execute("DELETE FROM revision_lessons WHERE project_id=?",(p["id"],))
        if last:
            db.executemany("INSERT INTO story_records VALUES (?,?,?,?,?,?,?,?)",(
                (p["id"],i,row["entity"],row["attribute"],row["record_kind"],row["from_chapter"],
                 row["until_chapter"],encode(row)) for i,row in enumerate(indexed_records(p))))
            dependencies=plot.dependency_hashes(p,last)
            lesson_rows=[]
            for c in chapters[:last]:
                if not plot.current(p,c["number"],dependencies):
                    break
                # Frozen imported chapters can be valid predecessors without a model receipt.
                audit=c.get("plot_audit") or {}
                keys=set(audit.get("repair_lessons",[]))
                keys.update(audit.get("revision_lessons",[]))
                if repairs_ready:
                    keys.update(audit.get("audit_lessons",[]))
                lesson_rows.extend((p["id"],c["uid"],genre,key) for key in keys if key in lessons.PLOT_CATEGORIES)
            db.executemany("INSERT INTO revision_lessons VALUES (?,?,?,?)",lesson_rows)
        db.execute("INSERT INTO story_index VALUES (?,?) ON CONFLICT(project_id) DO UPDATE SET basis=excluded.basis",
                   (p["id"],basis))

    @staticmethod
    def _query_story_records(db,pid,*,entity=None,chapter=None,fact_ids=None):
        where,params="project_id=?",[pid]
        if entity is not None:
            where+=" AND entity=?"
            params.append(entity)
        if chapter is not None:
            where+=" AND from_chapter<=? AND (until_chapter IS NULL OR until_chapter>?)"
            params.extend((chapter,chapter))
        if fact_ids is not None:
            if not fact_ids:
                return []
            where+=" AND kind='fact' AND json_extract(payload,'$.data.id') IN ("+",".join("?" for _ in fact_ids)+")"
            params.extend(fact_ids)
        return [load_record(payload) for payload, in db.execute(
            "SELECT payload FROM story_records WHERE "+where+" ORDER BY ordinal",params)]

    def story_records(self,pid,*,entity=None,chapter=None,fact_ids=None):
        self.file(pid)
        with self._transaction() as db:
            p=self._read(db,pid)
            _,basis=self._story_index_basis(p)
            previous=db.execute("SELECT basis FROM story_index WHERE project_id=?",(pid,)).fetchone()
            if previous and previous[0]==basis:
                return self._query_story_records(db,pid,entity=entity,chapter=chapter,fact_ids=fact_ids)
        with self._transaction(write=True) as db:
            self._index_story(db,self._read(db,pid))
            return self._query_story_records(db,pid,entity=entity,chapter=chapter,fact_ids=fact_ids)

    def revision_guidance(self,project,limit=4):
        with self._transaction() as db:
            rows=db.execute("""SELECT category, COUNT(DISTINCT chapter_uid) AS cases,
                            MAX(genre=?) AS matched
                            FROM revision_lessons JOIN projects ON projects.id=project_id
                            WHERE deleted_at IS NULL
                            GROUP BY category ORDER BY matched DESC, cases DESC, category LIMIT ?""",
                            (lessons.genre_key(project),limit)).fetchall()
        return [{"type":key,"guidance":lessons.GUIDANCE[key],"cases":count}
                for key,count,_ in rows if key in lessons.GUIDANCE]

    @staticmethod
    def _editor_draft(db, pid):
        row=db.execute("SELECT payload FROM editor_drafts WHERE project_id = ?",(pid,)).fetchone()
        return load_record(row[0]) if row else None

    def editor_draft(self, pid):
        self.file(pid)
        with self._transaction() as db:
            return self._editor_draft(db,pid)

    def save_editor_draft(self, pid, draft, previous_id):
        self.file(pid)
        with self._transaction(write=True) as db:
            self._active_revision(db,pid)
            previous=self._editor_draft(db,pid) or {}
            if previous.get("turn_version",previous.get("id"))!=previous_id:
                raise Problem("作品或修订对话已有更新，请重新打开修订助手。")
            db.execute("""INSERT INTO editor_drafts (project_id,payload) VALUES (?,?)
                          ON CONFLICT (project_id) DO UPDATE SET payload=excluded.payload""",(pid,encode(draft)))

    def apply_editor_draft(self, pid, draft_id, prepare):
        self.file(pid)
        with self._transaction(write=True) as db:
            draft=self._editor_draft(db,pid)
            if not draft or draft["id"]!=draft_id:
                raise Problem("这份修订方案已更新，请查看最新方案后确认。")
            if draft.get("applied_to"):
                return self._read(db,draft["applied_to"]),False
            source=self._read(db,pid)
            from book_editor import manuscript_basis
            matches=(manuscript_basis(source)==draft["plan_basis"] if draft.get("plan_basis")
                     else source["revision"]==draft.get("plan_revision",draft["base_revision"]))
            if not matches:
                raise Problem("作品在方案生成后已变动，请让 AI 根据现稿更新方案。")
            project=prepare(source,draft)
            if project["id"]==pid:
                self._backup(source,self.versions_path(pid)/f"{draft_id}-修订助手修订前.json")
            else:
                self.file(project["id"])
                if db.execute("SELECT 1 FROM projects WHERE id = ?",(project["id"],)).fetchone():
                    raise Problem("修订版编号已存在，请重新生成方案。")
            project.update(revision=project["revision"]+1,updated=now())
            self._write(db,project)
            draft["applied_to"]=project["id"]
            draft["turn_version"]=uuid.uuid4().hex
            db.execute("UPDATE editor_drafts SET payload = ? WHERE project_id = ?",(encode(draft),pid))
            return project,True

    def exists(self, pid):
        self.file(pid)
        with self._transaction() as db:
            return db.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone() is not None

    def revision_of(self, pid):
        """Lightweight primary-key revision lookup without reading or parsing the full manuscript JSON (ISS-040)."""
        self.file(pid)
        with self._transaction() as db:
            row = db.execute("SELECT revision FROM projects WHERE id = ? AND deleted_at IS NULL", (pid,)).fetchone()
            return int(row[0]) if row is not None else None

    def used_preset_ids(self):
        """Return set of built-in preset IDs (opening_spec) already used by active books (ISS-057)."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT json_extract(payload, '$.opening_spec') FROM projects "
                "WHERE deleted_at IS NULL AND json_extract(payload, '$.opening_spec') IS NOT NULL"
            ).fetchall()
            return {str(r[0]).strip() for r in rows if r and r[0]}

    def summaries(self):
        with self._transaction() as db:
            return [load_record(payload) for (payload,) in db.execute(
                "SELECT summary FROM projects WHERE deleted_at IS NULL ORDER BY updated DESC, id")]

    def read_diagnostic_checkpoints(self, pid=None):
        """Project only the fields used by saved_task, in the same order as summaries()."""
        fields = ("id", "state", "action", "message", "done", "total", "saved_at",
                  "step_kind", "step_value", "trace_id", "run_id", "step_id")
        paths = ", ".join(f"'$.{key}'" for key in fields)
        with self._transaction() as db:
            if pid is not None:
                self.file(pid)
                self._active_revision(db, pid)
            # Keep projects without a checkpoint: an in-memory job can still be visible.
            rows = db.execute(f"""
                WITH recent AS (
                    SELECT id, updated FROM projects
                    WHERE deleted_at IS NULL AND (? IS NULL OR id=?)
                    ORDER BY updated DESC, id LIMIT 12
                )
                SELECT recent.id, json_extract(coalesce(t.payload,
                    (SELECT json_extract(payload, '$.task_checkpoint') FROM projects WHERE id=recent.id)
                ), {paths})
                FROM recent LEFT JOIN task_checkpoints t ON t.project_id=recent.id
                ORDER BY recent.updated DESC, recent.id""", (pid, pid))
            return [(key, dict(zip(fields, load_record(raw))) if raw else {}) for key, raw in rows]

    def trash(self):
        with self._transaction() as db:
            cards = []
            for payload, deleted_at in db.execute(
                "SELECT summary, deleted_at FROM projects WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC, id"
            ):
                summary = load_record(payload)
                card = {key: summary[key] for key in ("id", "title", "genre")}
                card["work_type"]=summary.get("work_type","novel")
                cards.append(card | {"deleted_at": deleted_at})
            return cards

    def trash_project(self, pid):
        self._set_deleted(pid, deleted=True)

    def restore_project(self, pid):
        self._set_deleted(pid, deleted=False)

    def purge_project(self, pid):
        self.file(pid)
        with self._transaction(write=True) as db:
            row = db.execute("SELECT deleted_at FROM projects WHERE id = ?", (pid,)).fetchone()
            if row is None:
                return
            if row[0] is None:
                raise Problem("请先将作品移到最近删除，再彻底删除。")
            db.execute("DELETE FROM projects WHERE id = ?", (pid,))
            self._snapshots.pop(pid, None)

    def _set_deleted(self, pid, *, deleted):
        self.file(pid)
        with self._transaction(write=True) as db:
            row = db.execute(
                "SELECT revision, payload, deleted_at FROM projects WHERE id = ?", (pid,),
            ).fetchone()
            if row is None:
                raise Problem("没有找到这个项目。")
            revision, payload, deleted_at = row
            if (deleted_at is not None) == deleted:
                return
            metadata = load_record(payload)
            metadata["revision"] = revision + 1
            db.execute("""UPDATE task_checkpoints SET payload=json_set(payload, '$.revision', ?)
                          WHERE project_id=? AND json_type(payload, '$.revision') IS NOT NULL""",
                       (revision + 1, pid))
            db.execute("UPDATE projects SET revision = ?, payload = ?, deleted_at = ? WHERE id = ?",
                       (metadata["revision"], encode(metadata), now() if deleted else None, pid))
            db.execute("UPDATE project_progress SET revision=? WHERE project_id=? AND revision=?",
                       (metadata["revision"], pid, revision))

    def _write(self, db, p, *, bulk=False):
        pid = p["id"]
        sync_checkpoint_revision(p)
        before = None if bulk else self._snapshot(pid, p["revision"] - 1)
        previous_chapters = before["chapters"] if before is not None else []
        old_by_uid = {c["uid"]: (i, c) for i, c in enumerate(previous_chapters)}
        current = {c["uid"] for c in p["chapters"]}
        if len(current) != len(p["chapters"]):
            raise Problem("作品包含重复的章节编号标识，无法保存。")
        progress_row = (db.execute("SELECT payload FROM project_progress WHERE project_id=? AND revision=?",
                                   (pid, before["revision"])).fetchone() if before is not None else None)
        book_stats = load_record(progress_row[0])["progress"] if progress_row else None
        if book_stats is not None:
            book_stats.pop("planned")
            book_stats.update(chapters=len(current), target=p["goal"])
            for uid in old_by_uid.keys() - current:
                self._adjust_stats(book_stats, old_by_uid[uid][1], -1)
        chapter_rows = []
        cached_chapters = []
        for i, chapter in enumerate(p["chapters"]):
            old_position, old_chapter = old_by_uid.get(chapter["uid"], (None, None))
            if (old_chapter is not None and getattr(old_chapter["body"], "_stored", False)
                    and chapter["body"] == old_chapter["body"]
                    and plot.same_record(chapter | {"body": old_chapter["body"]}, old_chapter)):
                p["chapters"][i] = chapter | {"body": old_chapter["body"]}
                cached_chapters.append(old_chapter)
                if i != old_position:
                    db.execute("UPDATE chapters SET position=? WHERE project_id=? AND uid=?", (i, pid, chapter["uid"]))
                continue
            serialized, clean = _encode_chapter(chapter)
            p["chapters"][i] = clean
            cached_chapters.append(deepcopy(clean))
            chapter_rows.append((pid, clean["uid"], i, serialized))
            if book_stats is not None:
                if old_chapter is not None:
                    self._adjust_stats(book_stats, old_chapter, -1)
                self._adjust_stats(book_stats, clean, 1)
        sync_serial_state(p)
        book_stats = stats(p) if book_stats is None else book_stats
        summary = ({key: p[key] for key in ("id", "title", "genre", "updated")} | book_stats |
                   {"work_type":p.get("work_type","novel")})
        if p.get("edit_revision"):
            summary["is_revision"]=True
        self._write_metadata(db, p, summary, before)
        self._write_history_if_changed(db, p, before)
        previous = (old_by_uid.keys() if before is not None else
                    {uid for (uid,) in db.execute("SELECT uid FROM chapters WHERE project_id = ?", (pid,))})
        db.executemany("DELETE FROM chapters WHERE project_id = ? AND uid = ?",
                       ((pid, uid) for uid in previous - current))
        db.executemany(
            """INSERT INTO chapters (project_id, uid, position, payload) VALUES (?, ?, ?, ?)
               ON CONFLICT (project_id, uid) DO UPDATE SET position=excluded.position, payload=excluded.payload
               WHERE chapters.position<>excluded.position OR chapters.payload<>excluded.payload""",
            chapter_rows,
        )
        if before is None or not plot.same_record(before.get("task_checkpoint"), p.get("task_checkpoint")):
            self._write_task(db, p)
        self._write_progress(db, p, book_stats)
        self._index_story(db,p)
        return cached_chapters

    @staticmethod
    def _write_metadata(db, p, summary, before):
        excluded = {"chapters", "task_checkpoint", _HISTORY}
        metadata = {key: value for key, value in p.items() if key not in excluded}
        if before is not None:
            removed = before.keys() - metadata.keys() - excluded
            dirty = {key: value for key,value in metadata.items()
                     if key not in before or not plot.same_record(value, before[key])}
            _, clean = dump_record(dirty)
            if all(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", key) for key in removed | dirty.keys() | clean.keys()):
                removed |= dirty.keys() - clean.keys()
                for key in removed:
                    p.pop(key, None)
                    db.execute("UPDATE projects SET payload=json_remove(payload, ?) WHERE id=?", ("$."+key, p["id"]))
                p.update(clean)
                # Older SQLite JSON1 releases can misapply a multi-value update
                # containing several nested objects. Single-field updates share this transaction.
                for key, value in clean.items():
                    db.execute("UPDATE projects SET payload=json_set(payload, ?, json(?)) WHERE id=?",
                               ("$."+key, encode(value), p["id"]))
                db.execute("UPDATE projects SET revision=?, updated=?, summary=? WHERE id=?",
                           (p["revision"], p["updated"], encode(summary), p["id"]))
                return
        serialized, clean = dump_record(metadata)
        for key in metadata.keys() - clean.keys():
            del p[key]
        p.update(clean)
        db.execute("""INSERT INTO projects (id, revision, updated, payload, summary) VALUES (?, ?, ?, ?, ?)
                      ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, updated=excluded.updated,
                      payload=excluded.payload, summary=excluded.summary""",
                   (p["id"], p["revision"], p["updated"], serialized, encode(summary)))

    @staticmethod
    def _adjust_stats(total, chapter, sign):
        total["written"] += sign * bool(chapter["body"].strip())
        total["final"] += sign * (chapter["status"] == "final")
        total["words"] += sign * count(chapter["body"])

    @staticmethod
    def _legacy_history(db, pid):
        row = db.execute("SELECT json_extract(payload, '$.chapter_artifact_history') FROM projects WHERE id=?",
                         (pid,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _write_history(db, pid, history):
        if history is None:
            db.execute("DELETE FROM chapter_artifact_archive WHERE project_id=?", (pid,))
            clean = None
        else:
            raw, clean = dump_record(history)
            db.execute("""INSERT INTO chapter_artifact_archive VALUES (?, ?)
                          ON CONFLICT(project_id) DO UPDATE SET payload=excluded.payload""", (pid, raw))
        db.execute("""UPDATE projects SET payload=json_remove(payload, '$.chapter_artifact_history')
                      WHERE id=? AND json_type(payload, '$.chapter_artifact_history') IS NOT NULL""", (pid,))
        return clean

    def _write_history_if_changed(self, db, p, before):
        pid = p["id"]
        history = p.get(_HISTORY)
        if (before is None or not plot.same_record(before.get(_HISTORY), history)
                or self._legacy_history(db, pid) is not None):
            clean = self._write_history(db, pid, history)
            if clean is not None:
                p[_HISTORY] = clean

    def _checkpoint_history(self, db, pid, fields):
        archive = (fields or {}).get("chapter_artifact_archive")
        if fields is not None and _HISTORY in fields:
            return True, self._write_history(db, pid, fields[_HISTORY])
        legacy = self._legacy_history(db, pid)
        if archive is None and legacy is None:
            return False, None
        row = db.execute("SELECT payload FROM chapter_artifact_archive WHERE project_id=?", (pid,)).fetchone()
        raw = row[0] if row else legacy
        history = load_record(raw) if raw else []
        if archive is not None:
            history.append(archive)
        return True, self._write_history(db, pid, history)

    @staticmethod
    def _write_task(db, p):
        pid = p["id"]
        if p.get("task_checkpoint") is None:
            db.execute("DELETE FROM task_checkpoints WHERE project_id = ?", (pid,))
        else:
            serialized_task, p["task_checkpoint"] = dump_record(p["task_checkpoint"])
            db.execute(
                """INSERT INTO task_checkpoints (project_id, payload) VALUES (?, ?)
                   ON CONFLICT (project_id) DO UPDATE SET payload=excluded.payload""",
                (pid, serialized_task),
            )

    def _daily_backup(self, db, pid, updated, previous):
        backup = self.versions_path(pid) / (updated[:10] + "-自动.json")
        if not backup.exists():
            self._backup(previous if previous is not None else self._read(db, pid), backup)

    def save_checkpoint(self, pid, revision, checkpoint, *, fields=None):
        """Patch only task fields from an already checked project revision."""
        self.file(pid)
        updated = now()
        with self.lock:
            with self._transaction(write=True) as db:
                if self._active_revision(db, pid) != revision:
                    raise Problem("保存期间作品被另一个窗口修改，本次候选未覆盖新内容，请重新载入。")
                before = self._snapshot(pid, revision)
                self._daily_backup(db, pid, updated, before)
                changes = {"revision": revision + 1, "updated": updated}
                db.execute("""UPDATE projects SET revision=?, updated=?,
                              payload=json_set(payload,'$.revision',?,'$.updated',?),
                              summary=json_set(summary,'$.updated',?) WHERE id=?""",
                           (revision + 1, updated, revision + 1, updated, updated, pid))
                history_updated, history = self._checkpoint_history(db, pid, fields)
                for key in ("chapter_artifact", "usage"):
                    if fields is not None and key in fields:
                        serialized, changes[key] = dump_record(fields[key])
                        db.execute("UPDATE projects SET payload=json_set(payload, ?, json(?)) WHERE id=?",
                                   ("$."+key, serialized, pid))
                db.execute("UPDATE project_progress SET revision=? WHERE project_id=? AND revision=?",
                           (revision + 1, pid, revision))
                task = {"id": pid, "revision": revision + 1, "task_checkpoint": checkpoint}
                sync_checkpoint_revision(task)
                self._write_task(db, task)
                changes["task_checkpoint"] = task["task_checkpoint"]
            if before is not None:
                cached = before | deepcopy(changes)
                if history_updated:
                    if history is None:
                        cached.pop(_HISTORY, None)
                    else:
                        cached[_HISTORY] = deepcopy(history)
                self._remember(cached)
        return revision + 1

    def save(self, p, *, expected_revision=None, bulk=False):
        pid = p["id"]
        self.file(pid)
        updated = now()
        with self.lock:
            return self._save_locked(p, pid, updated, expected_revision, bulk)

    def _save_locked(self, p, pid, updated, expected_revision, bulk):
        with self._transaction(write=True) as db:
            previous = db.execute("SELECT revision, deleted_at FROM projects WHERE id = ?", (pid,)).fetchone()
            expected = p["revision"] if expected_revision is None else expected_revision
            if previous is not None and previous[1] is not None:
                raise Problem("作品已移到最近删除，请先恢复。")
            if previous is not None and previous[0] != expected:
                raise Problem("保存期间作品被另一个窗口修改，本次候选未覆盖新内容，请重新载入。")
            if previous is None and expected_revision is not None:
                raise Problem("没有找到待保存的项目。")
            revision = (previous[0] if previous else p["revision"]) + 1
            if previous is not None:
                before = self._snapshot(pid, previous[0])
                if before is None and not bulk:
                    before = self._read(db, pid)
                    self._remember(before)
                self._daily_backup(db, pid, updated, before)
            saved = p | {"revision": revision, "updated": updated, "chapters": list(p["chapters"])}
            if bulk:
                cached_chapters = self._write(db, saved, bulk=True)
            else:
                cached_chapters = self._write(db, saved)
            # Prior chapter entries are private to the cache. Copy only changed chapters and
            # mutable metadata; never share a chapter dict with the caller.
            if cached_chapters is not None:
                snapshot = deepcopy({k: v for k, v in saved.items() if k not in {"chapters", _HISTORY}})
                if _HISTORY in saved:
                    before = self._snapshot(pid, revision - 1)
                    old_history = before.get(_HISTORY) if before else None
                    snapshot[_HISTORY] = (old_history if plot.same_record(old_history, saved[_HISTORY])
                                          else deepcopy(saved[_HISTORY]))
                snapshot["chapters"] = cached_chapters
            else:
                snapshot = None
        if snapshot is None:
            self._snapshots.pop(pid, None)
        else:
            self._remember(snapshot)
        p.update(saved)
        return p

    def versions_path(self, pid):
        self.file(pid)
        return self.database.parent / f"{self.database.stem}.backups" / pid

    def _backup(self, p, dest):
        atomic_bytes(dest, encode(p).encode("utf-8"))
        folder = self.versions_path(p["id"])
        for old in self.versions(p["id"])[24:]:
            (folder / old).unlink(missing_ok=True)
        return dest.name

    def checkpoint(self, pid, label, *, filename=None):
        with self.lock:
            item = self.read(pid)
            folder = self.versions_path(pid)
            if filename is None:
                label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", redact_text(str(label)))[:60]
                filename = folder / f"{now().replace(':', '-')}-{uuid.uuid4().hex[:6]}-{label}.json"
            dest = Path(filename).resolve()
            if dest.parent != folder.resolve() or dest.suffix != ".json":
                raise Problem("作品备份须写入当前作品的备份目录。")
            return self._backup(item, dest)

    def version_entries(self, pid):
        """Return structured metadata for saved checkpoints of a project (newest first)."""
        folder = self.versions_path(pid)
        out = []
        for name in self.versions(pid):
            path = folder / name
            try:
                raw = load_record(path.read_text(encoding="utf-8-sig"))
                chs = raw.get("chapters") or []
                written = sum(1 for c in chs if (c.get("body") or "").strip())
                words = sum(sum(not ch.isspace() for ch in (c.get("body") or "")) for c in chs)
                # Filename pattern: YYYY-MM-DDTHH-MM-SSZ-<6hex>-<label>.json
                parts = name.removesuffix(".json").split("-", 6)
                label = parts[-1] if len(parts) >= 7 else name.removesuffix(".json")
                out.append({
                    "name": name,
                    "label": label,
                    "revision": raw.get("revision", 0),
                    "written": written,
                    "planned": len(chs),
                    "words": words,
                    "has_plan_audit": bool(raw.get("plan_audit")),
                    "updated": raw.get("updated", ""),
                })
            except (OSError, ValueError, TypeError):
                continue
        return out

    def restore_version(self, pid, filename, *, expected_revision=None):
        """Restore a project from one of its saved checkpoints after backing up current state."""
        with self.lock:
            folder = self.versions_path(pid).resolve()
            if not isinstance(filename, str) or "/" in filename or "\\" in filename or not filename.endswith(".json"):
                raise Problem("无效的快照文件名。")
            target = (folder / filename).resolve()
            if target.parent != folder or not target.is_file():
                raise Problem("找不到指定的作品快照。")
            try:
                snap = load_record(target.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise Problem(f"无法读取作品快照：{exc}") from exc
            if not isinstance(snap, dict) or snap.get("id") != pid or not isinstance(snap.get("chapters"), list):
                raise Problem("该快照与当前作品不匹配或格式受损。")
            current = self.read(pid)
            if expected_revision is not None and current["revision"] != expected_revision:
                raise Problem("恢复期间作品已修改，请刷新版本后重试。")
            self.checkpoint(pid, "回滚前自动备份")
            # Ensure monotonic revision so UI/locks immediately detect the restored state.
            snap["revision"] = max(int(current.get("revision") or 0), int(snap.get("revision") or 0))
            snap.pop("task_checkpoint", None)
            return self.save(snap, expected_revision=current["revision"], bulk=True)

    def _import(self, source, *, expected_id=None):
        path = Path(source)
        try:
            p = load_record(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise Problem("无法读取选中的作品备份，请核对 JSON 编码和格式。") from None
        return self._import_payload(p, expected_id=expected_id)

    def _import_payload(self, p, *, expected_id=None):
        if not isinstance(p, dict) or not isinstance(p.get("chapters"), list):
            raise Problem("这份 JSON 不是完整的作品档案。")
        pid = p.get("id")
        self.file(pid)
        if expected_id is not None and expected_id != pid:
            raise Problem("作品档案的文件名和作品标识不一致。")
        if type(p.get("revision")) is not int or p["revision"] < 0:
            raise Problem("作品档案的版本号无效。")
        for key in ("title", "genre", "updated"):
            if not isinstance(p.get(key), str):
                raise Problem(f"作品档案缺少有效字段：{key}。")
        if any(type(p.get(key)) is not int or p[key] < 1 for key in ("goal", "chapter_size")):
            raise Problem("作品档案缺少有效的总字数或章均字数。")
        identity = uuid.UUID(pid)
        for index, chapter in enumerate(p["chapters"], 1):
            if (not isinstance(chapter, dict) or chapter.get("number") != index
                    or not all(isinstance(chapter.get(key), str) for key in ("body", "status", "title", "outline"))):
                raise Problem(f"作品档案第 {index} 章的编号或内容无效。")
            chapter.setdefault("uid", uuid.uuid5(identity, f"legacy-chapter-{index}").hex)
            if not isinstance(chapter["uid"], str) or not chapter["uid"]:
                raise Problem(f"作品档案第 {index} 章的标识无效。")
        for index, row in enumerate(p.get("chapter_trash", [])):
            row["chapter"].setdefault("uid", uuid.uuid5(identity, f"legacy-trash-{index}").hex)
        with self._transaction(write=True) as db:
            existing = db.execute("SELECT deleted_at FROM projects WHERE id = ?", (pid,)).fetchone()
            if existing is not None:
                if existing[0] is not None:
                    return None, False
                return self._read(db, pid), False
            self._write(db, p, bulk=True)
        return p, True

    def import_json(self, source):
        """Import a legacy project or JSON snapshot once by its stable project ID."""
        p, _ = self._import(source)
        if p is None:
            raise Problem("作品已移到最近删除，请先恢复。")
        return p

    def import_json_bytes(self, raw):
        try:
            value = load_record(raw.decode("utf-8-sig"))
        except (UnicodeError, ValueError):
            raise Problem("无法读取选中的作品备份，请核对 JSON 编码和格式。") from None
        p, _ = self._import_payload(value)
        if p is None:
            raise Problem("作品已移到最近删除，请先恢复。")
        return p

    def import_legacy(self, directory):
        imported, skipped, errors = [], [], []
        for path in sorted(Path(directory).glob("*.json")):
            if not re.fullmatch("[a-f0-9]{32}", path.stem):
                continue
            try:
                _, added = self._import(path, expected_id=path.stem)
                (imported if added else skipped).append(path.stem)
            except (Problem, KeyError, TypeError, ValueError) as exc:
                errors.append({"file": path.name, "message": str(exc)})
        return {"imported": imported, "skipped": skipped, "errors": errors}
