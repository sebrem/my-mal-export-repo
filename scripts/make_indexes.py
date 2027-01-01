#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_title_lang_index.py - mal_title_lang_index.json (id -> jp/EN/DE/Synonyme).

Patch 2027-01-01 (EN-Titel-Blind-Spot-Fix, Beleg "Jack-of-All-Trades" /
MAL 61128+63778): Der Status-Slim-Index traegt nur den (JP-)Haupttitel;
EN getitelte News-Funde waren fuer den Ad-hoc-Grep unsichtbar ->
False-Negative-"untracked"-Verdicts. DIESE Datei liefert die
Titel-Aufloesung als EIGENEN, schlanken Uebersetzungs-Index
(getrennt von den Status-Slim-Indizes; Status nachschlagen ->
mal_anime_index.json / mal_manga_index.json).

Bewusst STANDALONE (statt zusaetzlicher make_indexes.py-Funktion):
43-KB-Pastes werden von der GitHub-App ab ~20 KB abgeschnitten
(Beleg dc9cc80); dieses Skript bleibt unter der Paste-Grenze.

Quellen je Eintrag:
  - mal_anime.json / mal_manga.json: "title" (jp),
    alternative_titles.en, alternative_titles.synonyms (Cap 4, dedup)
  - de_titles.tsv: kuratierte DE-Titel (mal_id + medium + de_titel;
    mehrere je id moeglich; auch Bestandskaeufe ohne MAL-Tracking)

Groessen-Guards: Synonym-Cap 4, leere Felder weggelassen -> Datei
klar unter der ~1-MB-Connector-Grenze. Das Skript aktualisiert
ZUSAETZlich seinen eigenen Eintrag in index_manifest.json
("Index-Index"-Pflicht); die MANIFEST_REGISTRY-Zeile in
make_indexes.py ist als Desktop-Nachtrag offen (kleiner Paste).

Aufruf: python3 scripts/make_title_lang_index.py
(laeuft in mal-export.yml direkt nach make_indexes.py --mal)
"""
import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = "mal_title_lang_index.json"


def load_json(path):
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dump_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")


def build():
    entries = {}
    for kind in ("anime", "manga"):
        data = load_json(os.path.join(ROOT, "mal_%s.json" % kind))
        if data is None:
            print("SKIP mal_%s.json (fehlt)" % kind)
            continue
        for item in data.get("list", []):
            mal_id = str(item.get("id") or "")
            if not mal_id:
                continue
            jp = item.get("title")
            at = item.get("alternative_titles") or {}
            en = at.get("en")
            # Synonyme: dedup (casefold), jp/en nicht doppelt, Cap 4
            syn, seen = [], {s.casefold() for s in (jp, en) if s}
            for s in (at.get("synonyms") or []):
                if not s or s.casefold() in seen:
                    continue
                seen.add(s.casefold())
                syn.append(s)
                if len(syn) >= 4:
                    break
            e = entries.get(mal_id)
            if e is None:
                entries[mal_id] = {"kind": kind, "jp": jp,
                                  "en": en, "de": [], "syn": syn}
            else:
                # gleiche id in anime+manga: nicht still verschlucken
                e["kind"] = "%s+%s" % (e["kind"], kind)
                if not e.get("en") and en:
                    e["en"] = en
                for s in syn:
                    if s not in e["syn"] and len(e["syn"]) < 4:
                        e["syn"].append(s)
    # Kuratierte DE-Titel aus de_titles.tsv
    n_de = 0
    de_path = os.path.join(ROOT, "de_titles.tsv")
    if os.path.isfile(de_path):
        with open(de_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.rstrip("\n").rstrip("\r")
                if not line or line.startswith("mal_id\t"):
                    continue
                parts = line.split("\t")
                if len(parts) < 3 or not parts[2]:
                    continue
                mal_id, medium, de_titel = parts[0], parts[1], parts[2]
                e = entries.get(mal_id)
                if e is None:
                    # DE-Titel ohne MAL-Listeneintrag trotzdem aufnehmen
                    # (Bestandskauf ohne MAL-Tracking ist lookup-relevant)
                    e = entries[mal_id] = {"kind": medium, "jp": None,
                                           "en": None, "de": [], "syn": []}
                if de_titel not in e["de"]:
                    e["de"].append(de_titel)
                n_de += 1
    # leere Felder weglassen (Groessen-Guard)
    for e in entries.values():
        if not e["de"]:
            e.pop("de")
        if not e["syn"]:
            e.pop("syn")
        if e.get("en") is None:
            e.pop("en", None)
        if e.get("jp") is None:
            e.pop("jp", None)
    out = {
        "generated_at": datetime.now(timezone.utc)
                         .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": ("mal_anime.json/mal_manga.json (alternative_titles) "
                   "+ de_titles.tsv"),
        "count": len(entries),
        "note": ("Uebersetzungs-Index (id -> jp/en/de/syn, Cap 4); "
                 "Titel-Aufloesung EN/DE/JP; Status nachschlagen -> "
                 "mal_anime_index.json / mal_manga_index.json"),
        "entries": entries,
    }
    dst = os.path.join(ROOT, OUT)
    dump_json(dst, out)
    print("OK %s (%d ids, %d DE-Titel)" % (OUT, len(entries), n_de))
    return dst


def update_manifest(dst):
    """Eigenen Eintrag in index_manifest.json upsen (Index-Index-Pflicht).

    Laeuft nach make_indexes.py --mal (Manifest existiert dann); fehlt es
    noch, wird das Manifest hier still uebersprungen (nicht erzeugt).
    """
    mpath = os.path.join(ROOT, "index_manifest.json")
    manifest = load_json(mpath)
    if manifest is None:
        print("SKIP Manifest-Update (index_manifest.json fehlt noch)")
        return
    st = os.stat(dst)
    entry = {
        "file": OUT,
        "purpose": ("id -> jp/EN/DE-Titel + max. 4 Synonyme "
                    "(Uebersetzungs-Index, Titel-Aufloesung)"),
        "source": ("mal_anime.json/mal_manga.json (alternative_titles) "
                   "+ de_titles.tsv"),
        "generated_by_flag": "(make_title_lang_index.py, separat)",
        "generated_by_workflow": "mal-export.yml (Mo)",
        "exists": True,
        "size_bytes": st.st_size,
        "mtime_utc": datetime.fromtimestamp(
            st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at": datetime.now(timezone.utc)
                        .strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    indexes = manifest.get("indexes") or []
    for i, e in enumerate(indexes):
        if e.get("file") == OUT:
            indexes[i] = entry
            break
    else:
        indexes.append(entry)
    manifest["indexes"] = indexes
    manifest["counts"] = {
        "registered": len(indexes),
        "existing": sum(1 for e in indexes if e.get("exists")),
    }
    dump_json(mpath, manifest)
    print("OK index_manifest.json (%s registriert)" % OUT)


if __name__ == "__main__":
    path = build()
    update_manifest(path)
