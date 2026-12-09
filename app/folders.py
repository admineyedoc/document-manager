"""Folders in the sidebar: views of the documents by documents.source.

A folder is made in the app (setting "doc_folders"), or is a watch folder (Settings → More watch folders), whose
imports are listed under its name. A made folder and a watch folder with the same name are one folder: watching a
share as "Work" fills the "Work" folder. A name that's in neither list any more but still has documents is listed
too, so those documents stay reachable.
"""
import json

from . import db, watcher

MAX_NAME = 40


def made() -> list[str]:
    try:
        return [n for n in json.loads(db.get_setting("doc_folders") or "[]") if isinstance(n, str)]
    except ValueError:
        return []


def _save_made(names: list[str]):
    db.set_setting("doc_folders", json.dumps(names))


def listing() -> list[dict]:
    """Every folder for the sidebar, in order: watch folders, made folders, then leftovers; with counts."""
    counts = db.source_counts()
    watched = [w["name"] for w in watcher.extra_folders()]
    names = list(dict.fromkeys(watched + made()))
    names += sorted(n for n in counts if n not in names)
    mine = set(made())
    return [{"value": n, "count": counts.get(n, 0), "watched": n in watched, "made": n in mine} for n in names]


def names() -> list[str]:
    return [f["value"] for f in listing()]


def clean_name(name: str, taken: list[str]) -> str:
    name = " ".join(str(name or "").split())
    if not name or len(name) > MAX_NAME:
        raise ValueError(f"A folder name needs 1 to {MAX_NAME} characters")
    same = next((t for t in taken if t.lower() == name.lower()), None)
    if same:
        raise ValueError(f"There's already a folder named “{same}”")
    return name


def create(name: str) -> str:
    name = clean_name(name, names())
    _save_made(made() + [name])
    return name


def rename(old: str, new: str) -> str:
    """Rename a folder; its documents (and, for a watch folder, the watched share) go along."""
    if old not in names():
        raise KeyError(old)
    new = clean_name(new, [n for n in names() if n != old])
    _save_made([new if n == old else n for n in made()])
    watch = watcher.extra_folders()
    if any(w["name"] == old for w in watch):
        db.set_setting("watch_folders", json.dumps([w | {"name": new} if w["name"] == old else w for w in watch]))
        watcher.rename_status(old, new)
    db.rename_source(old, new)
    return new


def delete(name: str) -> int:
    """Remove a folder made in the app. Its documents stay in the library (All documents). Returns how many."""
    if any(w["name"] == name for w in watcher.extra_folders()):
        raise ValueError(f"“{name}” is a watched folder. Remove it in Settings → More watch folders first.")
    if name not in names():
        raise KeyError(name)
    _save_made([n for n in made() if n != name])
    return db.clear_source(name)
