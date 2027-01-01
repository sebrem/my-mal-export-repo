#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_indexes.py – Slim-Index-Dateien fuer Ad-hoc-Abfragen (Vibe-Session-Schutz).

Hintergrund (2026-11-02, Beleg Session "Waiting in the Summer"):
Der GitHub-Connector liefert jede Repo-Datei IMMER komplett in den Session-Speicher
(auch wenn das Aufruf-Skript danach per ID filtert). mal_anime.json (~2 MB) und
streaming_rollcheck.json (~700 KB, wachsend mit jedem Cycle) sprengen bei
Mehrfach-Abruf das 8-MB-Session-Limit. Ad-hoc-Fragen brauchen aber nur
id/Titel/Status/Score bzw. verdict/Anbieter – dafuer dienen diese Indexe.

Erzeugt (jeweils im Repo-Root, neben den Quelldateien):
- aus mal_anime.json / mal_manga.json:
    mal_anime_index.json / mal_manga_index.json
    Eintraege: id, title, status, score, progress (Ep./Kap.), updated_at,
    media_type
- aus streaming_rollcheck.json:
    streaming_rollcheck_index.json
      entries[<mal_id>] = {title, mal_status, checked_at, verdict,
                           match_confidence, providers[...]}  (+ Kopf-Metadaten)
    streaming_rollcheck_hits.json
      nur Treffer-Verdicts (hit_* / *_caveat / de_legal_only) mit vollem
      result-Block – kleine Datei fuer Monitoring-/Lane-Checks.

Zweiter Ausbau (2026-11-02, Nachfrage "weitere Indizes"):
- aus anime_db.json:        anime_db_index.json (id -> Titel, AniList-Kern, Genres, Top-Tags)
- aus anilist_dump.json:     anilist_index.json  (idMal -> AniList-Status/Score/Genres/Airing)
- aus staff_harvest.json:    staff_harvest_index.json (Aggregate + id -> Staff-Namen)
- aus abo_snapshots/de_licenses.json: abo_snapshots/de_licenses_index.json
                             (id -> Titel, mu_licensed, mu_status, Verlagsnamen)

Dritter Ausbau (2026-11-21, Beleg Session "Season-Scan Winter 2027"):
- abo_snapshots/abo_index.json  (NEU, Flag --aboindex)
      Slim-Abo-Index: normierter Titel -> Katalog-Zugehoerigkeiten
      (mangaplus, mangaup, mangaplaza, jnc, jnc_nina, manga_million, akibapass;
       seit 2026-12-18 zusaetzlich webtoon_de + webtoon_en aus den WEBTOON-
       Slim-Indizes, mal_id nur mit Kollisions-/Genre-Guard).
      Zweck: Schritt-0-Abo-Schnelltest in EINEM kleinen Abruf, ohne die
      zu grossen Sammel-Dateien title_index.tsv/json (1,6/3 MB – Connector
      liefert sie nicht mehr) oder die einzelnen Katalog-Snapshots anfassen
      zu muessen. Matching: normalisiert EXAKT (casefold, HTML-Entities
      dekodiert, Whitespace kollabiert) – KEIN Substring (Regel aus
      titel-matching.md gilt auch hier: Substring = Fehltreffer-Risiko).
- index_manifest.json           (NEU, laeuft IMMER am Ende jedes Aufrufs)
      "Index-Index" (Index-Manifest): Registry aller Index-Dateien mit
      Zweck, Quelle, erzeugendem Flag/Workflow, Existenz, Groesse, mtime.
      Damit ist auf einen kleinen Abruf sichtbar, welche Indizes existieren
      und wie sie heissen – ohne Doku und Repo-Listing kreuzen zu muessen.

Vierter Ausbau (2027-01-01, Beleg Session "Jack-of-All-Trades" / MAL 61128+63778):
- mal_title_lang_index.json  (NEU, laeuft mit Flag --mal mit)
      Uebersetzungs-/Titelvarianten-Index (id -> jp/en/de/syn), EIGENE Datei
      statt Zusaetzfeldern in den Status-Slim-Indizes (Sebastians
      Groessen-Einwand 01.01.: mal_*_index.json bleiben schlank und
      status-only; Titel-Aufloesung ist ein getrennter Abruf).
      Grund: Der Status-Slim-Index trug nur den (JP-)Haupttitel – EN
      getitelte News-Funde ("Jack-of-All-Trades, Party of None" vs.
      "Yuusha Party wo Oidasareta Kiyoubinbou") waren fuer den Ad-hoc-
      Grep UNSICHTBAR -> False-Negative-"untracked"-Verdicts.
      Quellen je Eintrag:
        - mal_anime.json / mal_manga.json: "title" (jp), alternative_
          titles.en, alternative_titles.synonyms (Cap 4, dedup, ohne
          jp/en-Dubletten; Feld seit Patch 2026-11-11 im Export)
        - de_titles.tsv: kuratierte DE-Titel (mal_id + medium +
          de_titel; mehrere DE-Titel je id als Liste)
      Format: entries["<mal_id>"] = {"kind": "anime"|"manga",
        "jp": str, "en": str|null, "de": [str], "syn": [str <=4]}
      Groessen-Guard: Synonym-Cap 4 + leere Felder weggelassen haelt
      die Datei klar unter der ~1-MB-Connector-Grenze (Sichtbarkeits-
      Regel index_manifest.json). Grep-Verwendung: News-Titel (EN/DE)
      hier aufloesen -> mal_id -> Status im mal_*_index.json nachschlagen
      (Regel "alle Varianten", titel-matching.md).

Fette Felder (Synopsen, Charaktere, externalLinks, relations, Rollen-Details,
Publisher-Notizen) bleiben bewusst NUR in den Voll-Dateien – sie werden bei
Bedarf gezielt einzeln abgerufen, nie fuer Flaechen-Checks.

Aufruf:
    python3 scripts/make_indexes.py --mal        # nur MAL-Indexe
    python3 scripts/make_indexes.py --rollcheck  # nur Rollcheck-Indexe
    python3 scripts/make_indexes.py --animedb --anilist --staff --delicenses
    python3 scripts/make_indexes.py --aboindex   # nur Abo-Slim-Index
    python3 scripts/make_indexes.py --manifest    # nur Manifest aktualisieren
    python3 scripts/make_indexes.py              # alles (inkl. Abo-Index)

Reine stdlib. Fehlt eine Quelldatei, wird ihr Index STILL UEBERSPRUNGEN
(nicht geloescht) – Workflows committen nur vorhandene Dateien.
"""
import argparse
import datetime
import html
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HIT_VERDICTS = {
    "hit_direct",
    "hit_channel",
    "hit_channel_candidate",
    "hit_cr_channel_caveat",
    "hit_adn_channel_caveat",
    "de_legal_only",
}

PROVIDER_LIST_KEYS = (
    "my_direct_hits",
    "my_channel_hits",
    "channel_candidates",
    "crunchyroll_channel_caveat",
    "adn_channel_caveat",
    "legal_de_other_providers",
    "buy_physical_offers",
)


def load_json(path):
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dump_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")


def mal_index(kind):
    src = os.path.join(ROOT, "mal_%s.json" % kind)
    data = load_json(src)
    if data is None:
        print("SKIP mal_%s_index.json (Quelldatei fehlt)" % kind)
        return None
    entries = []
    for item in data.get("list", []):
        ls = item.get("list_status") or {}
        progress = ls.get("num_episodes_watched")
        if progress is None:
            progress = ls.get("num_chapters_read")
        entries.append({
            "id": item.get("id"),
            "title": item.get("title"),
            "status": ls.get("status"),
            "score": ls.get("score"),
            "progress": progress,
            # num_volumes_read (MAL-Baende; manga-relevant, bei anime null).
            # Grundlage fuer bandgenaue Abgleiche (JNC-Einheiten-Regel:
            # Einheit = Volume; progress = Kapitel ist dafuer unbrauchbar).
            "volumes": ls.get("num_volumes_read"),
            "updated_at": ls.get("updated_at"),
            # media_type (tv/movie/ova/... bzw. manga/novel/one_shot/...):
            # ab MAL-Export mit media_type im fields-Param; bei aelteren
            # Exporten null. Trennt z. B. Manga vs. Light-Novel in mal_manga.json.
            "media_type": item.get("media_type"),
        })
    out = {
        "generated_at": data.get("generated_at"),
        "source": data.get("source"),
        "user": data.get("user"),
        "kind": kind,
        "count": len(entries),
        "note": "Slim-Index fuer Ad-hoc-Statusverifikation; Detailfelder -> mal_%s.json" % kind,
        "list": entries,
    }
    dst = os.path.join(ROOT, "mal_%s_index.json" % kind)
    dump_json(dst, out)
    print("OK %s (%d Eintraege)" % (os.path.basename(dst), len(entries)))
    return dst


def title_lang_index():
    """Uebersetzungs-Index (2027-01-01): id -> jp/en/de/synonyme.

    Getrennt von den Status-Slim-Indizes (Sebastians Groessen-Einwand):
    mal_anime_index/mal_manga_index bleiben status-only und schlank;
    Titel-Aufloesung EN/DE/JP laeuft ueber DIESE Datei. Quellen:
    mal_anime.json + mal_manga.json (title, alternative_titles) und
    de_titles.tsv (kuratierte DE-Titel, mehrere je id moeglich).
    """
    entries = {}
    for kind in ("anime", "manga"):
        data = load_json(os.path.join(ROOT, "mal_%s.json" % kind))
        if data is None:
            print("SKIP title_lang_index: mal_%s.json fehlt" % kind)
            continue
        for item in data.get("list", []):
            mal_id = str(item.get("id"))
            if not mal_id:
                continue
            jp = item.get("title")
            at = item.get("alternative_titles") or {}
            en = at.get("en")
            # Synonyme: dedup, jp/en nicht doppelt, Cap 4, non-empty
            syn = []
            seen = {s.casefold() for s in (jp, en) if s}
            for s in (at.get("synonyms") or []):
                if not s or s.casefold() in seen:
                    continue
                seen.add(s.casefold())
                syn.append(s)
                if len(syn) >= 4:
                    break
            e = entries.get(mal_id)
            if e is None:
                entries[mal_id] = {
                    "kind": kind,
                    "jp": jp,
                    "en": en,
                    "de": [],
                    "syn": syn,
                }
            else:
                # Doppelte id (selbe id in anime+ manga ist unueblich,
                # aber id-Kollisionen nicht still verschlucken):
                e["kind"] = e["kind"] + "+" + kind
                if not e.get("en") and en:
                    e["en"] = en
                for s in syn:
                    if s not in e["syn"] and len(e["syn"]) < 4:
                        e["syn"].append(s)
    # Kuratierte DE-Titel aus de_titles.tsv (mal_id + medium + de_titel)
    de_path = os.path.join(ROOT, "de_titles.tsv")
    n_de = 0
    if os.path.isfile(de_path):
        with open(de_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if not line or line.startswith("mal_id\t"):
                    continue
                parts = line.split("\t")
                if len(parts) < 3:
                    continue
                mal_id, _medium, de_titel = parts[0], parts[1], parts[2]
                if not de_titel:
                    continue
                e = entries.get(mal_id)
                if e is None:
                    # DE-Titel ohne MAL-Listeneintrag trotzdem aufnehmen
                    # (Bestandskauf ohne MAL-Tracking ist lookup-relevant).
                    e = entries[mal_id] = {
                        "kind": _medium, "jp": None, "en": None,
                        "de": [], "syn": [],
                    }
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
    out = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc)
                         .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "mal_anime.json/mal_manga.json (alternative_titles) + de_titles.tsv",
        "count": len(entries),
        "note": ("Uebersetzungs-Index (id -> jp/en/de/syn, Cap 4); Titel-"
                 "Aufloesung EN/DE/JP; Status nachschlagen -> "
                 "mal_anime_index.json / mal_manga_index.json"),
        "entries": entries,
    }
    dst = os.path.join(ROOT, "mal_title_lang_index.json")
    dump_json(dst, out)
    print("OK mal_title_lang_index.json (%d ids, %d DE-Titel)"
          % (len(entries), n_de))
    return dst


def provider_names(result):
    names = []
    for key in PROVIDER_LIST_KEYS:
        for hit in result.get(key) or []:
            code = hit.get("provider")
            name = hit.get("name") or ""
            label = "%s(%s)" % (code, key.split("_")[0]) if code else name
            if label and label not in names:
                names.append(label)
    return names


def rollcheck_index():
    src = os.path.join(ROOT, "streaming_rollcheck.json")
    data = load_json(src)
    if data is None:
        print("SKIP Rollcheck-Indexe (Quelldatei fehlt)")
        return None
    index_entries = {}
    hits = {}
    for mal_id, entry in (data.get("cycle_hits") or {}).items():
        verdict = entry.get("verdict")
        index_entries[mal_id] = {
            "title": entry.get("title"),
            "mal_status": entry.get("mal_status"),
            "checked_at": entry.get("checked_at"),
            "verdict": verdict,
            "match_confidence": entry.get("match_confidence"),
            "providers": provider_names(entry),
        }
        if verdict in HIT_VERDICTS:
            hits[mal_id] = entry
    # Aktueller Chunk (falls Titel noch nicht in cycle_hits uebernommen):
    for item in data.get("chunk_results") or []:
        mal_id = str(item.get("mal_id"))
        if mal_id in index_entries:
            continue
        result = item.get("result") or {}
        index_entries[mal_id] = {
            "title": item.get("title"),
            "mal_status": item.get("status"),
            "checked_at": data.get("run"),
            "verdict": result.get("verdict"),
            "match_confidence": result.get("match_confidence"),
            "providers": provider_names(result),
        }
        if result.get("verdict") in HIT_VERDICTS:
            hits[mal_id] = {
                "title": item.get("title"),
                "mal_status": item.get("status"),
                "checked_at": data.get("run"),
                "verdict": result.get("verdict"),
                "result": result,
            }
    index = {
        "run": data.get("run"),
        "cycle": data.get("cycle"),
        "cycle_progress": data.get("cycle_progress"),
        "cycle_hits_summary": data.get("cycle_hits_summary"),
        "note": "Slim-Index (mal_id -> verdict/Anbieter); Treffer-Details -> streaming_rollcheck_hits.json",
        "entries": index_entries,
    }
    dst_index = os.path.join(ROOT, "streaming_rollcheck_index.json")
    dst_hits = os.path.join(ROOT, "streaming_rollcheck_hits.json")
    dump_json(dst_index, index)
    dump_json(dst_hits, {
        "run": data.get("run"),
        "note": "Nur Treffer-Verdicts (%s)" % ", ".join(sorted(HIT_VERDICTS)),
        "entries": hits,
    })
    print("OK streaming_rollcheck_index.json (%d Eintraege)" % len(index_entries))
    print("OK streaming_rollcheck_hits.json (%d Treffer)" % len(hits))
    return dst_index


ANIME_DB_TAG_LIMIT = 8


def animedb_index():
    src = os.path.join(ROOT, "anime_db.json")
    data = load_json(src)
    if data is None:
        print("SKIP anime_db_index.json (Quelldatei fehlt)")
        return None
    entries = {}
    for t in data.get("titles", []):
        an = t.get("anilist") or {}
        tags = [
            {"name": tg.get("name"), "rank": tg.get("rank")}
            for tg in (an.get("tags") or [])[:ANIME_DB_TAG_LIMIT]
        ]
        entries[str(t.get("id"))] = {
            "title": t.get("title"),
            "romaji": an.get("romaji"),
            "english": an.get("english"),
            "format": an.get("format"),
            "episodes": an.get("episodes"),
            "seasonYear": an.get("seasonYear"),
            "averageScore": an.get("averageScore"),
            "genres": an.get("genres") or [],
            "tags": tags,
        }
    out = {
        "generated_at": data.get("generated_at"),
        "count": len(entries),
        "note": "Slim-Index (id -> Kern-Metadaten/Genres/Tags); Synopsen+Charaktere -> anime_db.json",
        "entries": entries,
    }
    dst = os.path.join(ROOT, "anime_db_index.json")
    dump_json(dst, out)
    print("OK anime_db_index.json (%d Eintraege)" % len(entries))
    return dst


def anilist_index():
    src = os.path.join(ROOT, "anilist_dump.json")
    data = load_json(src)
    if data is None:
        print("SKIP anilist_index.json (Quelldatei fehlt)")
        return None
    entries = {}
    for kind in ("anime", "manga"):
        for item in data.get(kind) or []:
            mal_id = item.get("idMal")
            if not mal_id:
                continue
            na = item.get("nextAiringEpisode") or {}
            entries[str(mal_id)] = {
                "kind": kind,
                "anilist_id": item.get("id"),
                "al_status": item.get("status"),
                "format": item.get("format"),
                "averageScore": item.get("averageScore"),
                "genres": item.get("genres") or [],
                "next_episode": na.get("episode"),
                "next_airing_at": na.get("airingAt"),
            }
    out = {
        "generated_at": data.get("generated_at"),
        "count": len(entries),
        "unmapped_count": len(data.get("unmapped") or []),
        "note": "Slim-Index (idMal -> AniList-Status/Score/Airing); externalLinks/relations -> anilist_dump.json",
        "entries": entries,
    }
    dst = os.path.join(ROOT, "anilist_index.json")
    dump_json(dst, out)
    print("OK anilist_index.json (%d Eintraege)" % len(entries))
    return dst


def _names(lst):
    return [p.get("name") for p in (lst or []) if p.get("name")]


def staff_index():
    src = os.path.join(ROOT, "staff_harvest.json")
    data = load_json(src)
    if data is None:
        print("SKIP staff_harvest_index.json (Quelldatei fehlt)")
        return None
    def slim(items):
        out = {}
        for it in items or []:
            out[str(it.get("id"))] = {
                "title": it.get("title"),
                "score": it.get("score"),
                "status": it.get("status"),
                "mangaka": _names(it.get("mangaka")),
                "original_story": _names(it.get("original_story")),
                "studios": it.get("studios") or [],
                "directors": _names(it.get("directors")),
                "chara_design": _names(it.get("chara_design")),
                "original_creator": _names(it.get("original_creator")),
                "series_composition": _names(it.get("series_composition")),
            }
        return out
    out = {
        "generated_at": data.get("generated_at"),
        "count_manga": data.get("count_manga"),
        "count_anime": data.get("count_anime"),
        "aggregates": data.get("aggregates"),
        "note": "Slim-Index (Aggregate + id -> Staff-NAMEN ohne Rollen); Rollen-Details -> staff_harvest.json",
        "manga": slim(data.get("manga")),
        "anime": slim(data.get("anime")),
    }
    dst = os.path.join(ROOT, "staff_harvest_index.json")
    dump_json(dst, out)
    print("OK staff_harvest_index.json (%d Manga, %d Anime)"
          % (len(out["manga"]), len(out["anime"])))
    return dst


def delicenses_index():
    src = os.path.join(ROOT, "abo_snapshots", "de_licenses.json")
    data = load_json(src)
    if data is None:
        print("SKIP de_licenses_index.json (Quelldatei fehlt)")
        return None
    entries = {}
    for mal_id, t in (data.get("titles") or {}).items():
        entries[str(mal_id)] = {
            "title": t.get("title"),
            "mal_status": t.get("status"),
            "mu_licensed": t.get("mu_licensed"),
            "mu_status": t.get("mu_status"),
            "publishers": [
                {"name": p.get("name"), "type": p.get("type")}
                for p in (t.get("publishers") or [])
            ],
            "last_checked": (t.get("last_checked") or "")[:10],
        }
    out = {
        "generated_at": data.get("generated_at"),
        "count": len(entries),
        "note": "Slim-Index (id -> Lizenzstatus/Verlagsnamen); Notes/mu_series_id -> de_licenses.json",
        "entries": entries,
    }
    dst = os.path