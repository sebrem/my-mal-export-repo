#!/usr/bin/env python3
"""
WEBTOON-Katalog-Harvester (Stand 01.12.2026, erste Iteration).

Oeffentliche Listen-API der WEBTOON-Webseite (KEIN Login, keine Cookies,
keine App-API mit HMAC-Signatur):

  https://m.webtoons.com/{lang}/genres/{genre-seo}/title?sortOrder=MANA&page=N

  -> JSON-Array mit je 12 Titeln (pageSize lt. window.__genreState__ der
     Genre-Seite), leere Liste signalisiert das Ende. Felder je Titel:
     titleNo, title, titleGroupName, representGenre, representGenreSeoCode,
     posterThumbnail, unsuitableForChildren, likeitCount,
     lastEpisodeRegisterYmdt (Epoch-ms), twoAuthorNames, synopsis, titleBadges.

  WICHTIG: nur m.webtoons.com liefert den /title-Endpunkt als JSON;
  www.webtoons.com antwortet dort mit 404 ("Unknown error"). Die Desktop-
  Genre-Seiten (/en/genres/romance) sind dagegen servergerendert und liefern
  die komplette Liste als HTML (kein JSON). sortOrder: MANA (Default),
  UPDATE, LIKEIT (LIKE -> HTTP 500).

  Hinweis zu "status": Die Listen-API enthaelt KEIN Ongoing/Completed-
  Feld; status wird aus titleBadges abgeleitet (NEW_SERIES/NEW_EPISODE).

Genres (Key -> SEO-Slug, lt. data-genre der Genre-Seite):
  ACTION, COMEDY, DRAMA, FANTASY, GRAPHIC_NOVEL, HEARTWARMING, HISTORICAL,
  HORROR, MYSTERY, ROMANCE, SF, SLICE_OF_LIFE, SPORTS, SUPER_HERO,
  SUPERNATURAL, THILLER, TIPTOON

Snapshots: abo_snapshots/webtoon_catalog_{language}.json (de, en; API auch es/fr)
Diff (new/removed/changed): Merge nach abo_changes.json["webtoon_<language>"].
Robustheit: Fehler pro Genre werden geloggt (Snapshot-Feld "errors"),
Brechen den Lauf nicht ab. Bewusst reine stdlib (urllib).
CLI: --language de|en (Default de), --sort MANA|UPDATE|LIKEIT,
     --genre <KEY> (nur ein Genre), --max-pages N (Sicherheitstopp).
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(os.environ.get("REPO_ROOT", str(Path.cwd())))
SNAP_DIR = REPO / "abo_snapshots"
SNAP_DIR.mkdir(exist_ok=True)
CHANGES_PATH = REPO / "abo_changes.json"


def snap_path(lang):
    """Snapshot-Datei je Sprache: webtoon_catalog_de.json / _en.json ..."""
    return SNAP_DIR / f"webtoon_catalog_{lang}.json"

HOST = "m.webtoons.com"
PAGE_SIZE = 12
DELAY_S = 0.4          # kleine Pause zwischen Requests ( konfigurierbar via --delay )
MAX_PAGES = 250        # Sicherheitsstopp pro Genre
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")

GENRES = [
    ("ACTION", "action"),
    ("COMEDY", "comedy"),
    ("DRAMA", "drama"),
    ("FANTASY", "fantasy"),
    ("GRAPHIC_NOVEL", "graphic_novel"),
    ("HEARTWARMING", "heartwarming"),
    ("HISTORICAL", "historical"),
    ("HORROR", "horror"),
    ("MYSTERY", "mystery"),
    ("ROMANCE", "romance"),
    ("SF", "sf"),
    ("SLICE_OF_LIFE", "slice_of_life"),
    ("SPORTS", "sports"),
    ("SUPER_HERO", "super_hero"),
    ("SUPERNATURAL", "supernatural"),
    ("THRILLER", "thriller"),
    ("TIPTOON", "tiptoon"),
]


def norm_title(t):
    """Normalisierung wie make_indexes.py (abo_index.json): casefold,
    Sonderzeichen -> Leerzeichen, Whitespace kollabieren."""
    t = html.unescape(html.unescape(t or ""))
    t = (t.replace("\u2019", "'").replace("\u2018", "'")
          .replace("\u2013", "-").replace("\u2014", "-"))
    t = re.sub(r"[^0-9a-z\u3040-\u30ff\u4e00-\u9fff\u3005\u300c\u300d ']+",
               " ", t.casefold())
    return re.sub(r"\s+", " ", t).strip()


def fetch_json(url, referer, retries=1):
    """GET mit Browser-Headern; wirft bei Fehler (wird oben geloggt)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        "Referer": referer,
        "X-Requested-With": "XMLHttpRequest",
    })
    last = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8",
                                                     errors="replace"))
        except (urllib.error.URLError, urllib.error.HTTPError,
                json.JSONDecodeError, ValueError) as e:
            last = e
            time.sleep(1.0)
    raise last


def fetch_genre(lang, genre_key, slug, sort, max_pages, delay):
    """Liefert die Titelliste eines Genres (alle Seiten)."""
    titles = []
    page = 1
    while page <= max_pages:
        url = (f"https://{HOST}/{lang}/genres/{slug}/title"
               f"?sortOrder={sort}&page={page}")
        referer = f"https://{HOST}/{lang}/genres/{slug}"
        batch = fetch_json(url, referer)
        if not isinstance(batch, list):
            raise ValueError(f"unerwartetes Antwortformat: {type(batch)}")
        if not batch:
            break
        titles.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        page += 1
        time.sleep(delay)
    return titles


def badge_status(badges):
    """status aus titleBadges; Listen-API hat kein Ongoing/Completed."""
    badges = badges or []
    if "NEW_SERIES" in badges:
        return "new_series"
    if "NEW_EPISODE" in badges:
        return "new_episode"
    return None


def iso_from_epoch_ms(ms):
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000,
                                  tz=timezone.utc).strftime("%Y-%m-%d")


def build_entries(raw_by_genre, lang):
    """{norm_title: entry}; sections = Genres, in denen der Titel gelistet war."""
    entries = {}
    for genre_key, titles in raw_by_genre.items():
        for t in titles:
            n = norm_title(t.get("title"))
            if not n:
                continue
            e = entries.get(n)
            if e is None:
                e = {
                    "title": t.get("title"),
                    "title_no": t.get("titleNo"),
                    "genre": t.get("representGenre"),
                    "url": (f"https://www.webtoons.com/{lang}/"
                            f"{t.get('representGenreSeoCode')}/"
                            f"{t.get('titleGroupName')}/list"
                            f"?title_no={t.get('titleNo')}"),
                    "status": badge_status(t.get("titleBadges")),
                    "updated": iso_from_epoch_ms(t.get("lastEpisodeRegisterYmdt")),
                    "authors": t.get("twoAuthorNames"),
                    "likes": t.get("likeitCount"),
                    "sections": [],
                }
                entries[n] = e
            if genre_key not in e["sections"]:
                e["sections"].append(genre_key)
    for e in entries.values():
        e["sections"].sort()
    return entries


def slug_of(url):
    """Sprach-unabhaengiger Titel-Slug aus der WEBTOON-URL
    (…/{lang}/{genre}/{slug}/list?title_no=N) — identisch ueber alle Sprachen."""
    m = re.search(r"webtoons\.com/\w+/[^/]+/([^/]+)/list", url or "")
    return m.group(1) if m else None


def enrich_other_language(entries, lang):
    """Reichert Entries um Titel/title_no der anderen Sprache an, gejoint ueber
    den URL-Slug (sprach-unabhaengig, kein Web-Lookup). Liefert Anzahl Matches."""
    other = "en" if lang == "de" else "de"
    sp_other = snap_path(other)
    if not sp_other.exists():
        return 0
    try:
        od = json.loads(sp_other.read_text(encoding="utf-8")).get("entries", {})
    except Exception:
        return 0
    other_by_slug = {}
    for e in od.values():
        s = slug_of(e.get("url"))
        if s:
            other_by_slug[s] = e
    n = 0
    for e in entries.values():
        s = slug_of(e.get("url"))
        e["slug"] = s
        m = other_by_slug.get(s) if s else None
        if m:
            e[f"title_{other}"] = m.get("title")
            e[f"title_no_{other}"] = m.get("title_no")
            n += 1
    return n


def load_alias_indexes():
    """Baut norm(titel) -> {mal_id/anilist_id/original_title} aus den im Repo
    vorhandenen Indizes (mal_alias_index.json = eigene MAL-Liste, anilist_dump.json =
    eigene AniList-Liste). Komplett OFFLINE, keine Web-Lookups."""
    idx = {}
    p = REPO / "mal_alias_index.json"
    if p.exists():
        try:
            for mid, e in json.loads(p.read_text(encoding="utf-8")).get("entries", {}).items():
                for t in [e.get("main")] + list(e.get("variants") or []):
                    n = norm_title(t)
                    if n:
                        idx.setdefault(n, {"mal_id": str(mid),
                                             "original_title": e.get("main")})
        except Exception:
            pass
    p = REPO / "anilist_dump.json"
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            for kind in ("manga", "anime"):
                for e in d.get(kind, []):
                    t = e.get("title") or {}
                    orig = t.get("romaji") or t.get("english") or t.get("native")
                    for c in [t.get("romaji"), t.get("english"), t.get("native")] \
                            + list(e.get("synonyms") or []):
                        n = norm_title(c)
                        if n:
                            cur = idx.setdefault(n, {})
                            if e.get("id"):
                                cur.setdefault("anilist_id", e["id"])
                            if e.get("idMal"):
                                cur.setdefault("mal_id", e["idMal"])
                            if orig:
                                cur.setdefault("original_title", orig)
        except Exception:
            pass
    return idx


def resolve_aliases(entries, alias_idx):
    """Annotiert Entries offline mit mal_id/anilist_id/original_title.
    Kandidaten in Reihenfolge: eigener Titel, Titel der anderen Sprache,
    URL-Slug (minus -> Leerzeichen). Liefert Match-Anzahl."""
    n = 0
    for e in entries.values():
        cands = [e.get("title"),
                 e.get("title_en") or e.get("title_de"),
                 (e.get("slug") or "").replace("-", " ") or None]
        for c in cands:
            nrm = norm_title(c)
            if nrm and nrm in alias_idx:
                for k, v in alias_idx[nrm].items():
                    e.setdefault(k, v)
                n += 1
                break
    return n


def diff(entries, meta, sp):
    """Snapshot schreiben + Delta gegen Vor-Snapshot (wie akibapass)."""
    old_entries = {}
    if sp.exists():
        try:
            old = json.loads(sp.read_text(encoding="utf-8"))
            old_entries = old.get("entries", {})
        except Exception:
            old_entries = {}
    new = sorted(t for t in entries if t not in old_entries)
    removed = sorted(t for t in old_entries if t not in entries)
    changed = sorted(t for t in entries
                     if t in old_entries and old_entries[t] != entries[t])
    snapshot = dict(meta)
    snapshot["count"] = len(entries)
    snapshot["entries"] = entries
    sp.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8")
    return {
        "new": {t: entries[t] for t in new},
        "removed": removed,
        "changed": {t: {"old": old_entries[t], "new": entries[t]}
                    for t in changed},
    }


def main():
    ap = argparse.ArgumentParser(description="WEBTOON-Katalog-Harvester")
    ap.add_argument("--language", default="de", choices=["de", "en"],
                    help="Sprachsektion (de oder en), Default: de")
    ap.add_argument("--sort", default="MANA",
                    choices=["MANA", "UPDATE", "LIKEIT"],
                    help="Sortierung der Listen-API, Default: MANA")
    ap.add_argument("--genre", default=None,
                    help="nur ein Genre (KEY, z. B. ROMANCE) - fuer Tests")
    ap.add_argument("--max-pages", type=int, default=MAX_PAGES,
                    help="Sicherheitsstopp Seiten pro Genre")
    ap.add_argument("--delay", type=float, default=DELAY_S,
                    help="Pause zwischen Requests in Sekunden")
    args = ap.parse_args()

    lang = args.language
    genres = ([g for g in GENRES if g[0] == args.genre.upper()]
              if args.genre else GENRES)
    if args.genre and not genres:
        print(f"webtoon: unbekanntes Genre {args.genre}")
        return 1

    raw_by_genre = {}
    errors = {}
    counts = {}
    for genre_key, slug in genres:
        try:
            titles = fetch_genre(lang, genre_key, slug, args.sort,
                                args.max_pages, args.delay)
            raw_by_genre[genre_key] = titles
            counts[genre_key] = len(titles)
            print(f"webtoon[{lang}] {genre_key}: {len(titles)} Titel")
        except Exception as e:
            errors[genre_key] = str(e)
            print(f"webtoon[{lang}] {genre_key}: FEHLER {e} "
                  "(Genre wird ausgelassen, Lauf bricht nicht ab)")
        time.sleep(args.delay)

    if not raw_by_genre:
        print("webtoon: keine Genre-Daten - Endpunkt pruefen "
              "(Block/497? Aenderung?)")
        return 1

    entries = build_entries(raw_by_genre, lang)
    meta = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "webtoons",
        "language": lang,
        "sort": args.sort,
        "api": f"https://{HOST}/{{lang}}/genres/{{genre}}/title?sortOrder={{sort}}&page=N",
        "genres": counts,
        "errors": errors,
    }
    n_joined = enrich_other_language(entries, lang)
    print(f"webtoon[{lang}]: {n_joined}/{len(entries)} Titel per Slug-Join "
          f"mit {'en' if lang == 'de' else 'de'}-Snapshot verknuepft")
    alias_idx = load_alias_indexes()
    n_alias = resolve_aliases(entries, alias_idx) if alias_idx else 0
    print(f"webtoon[{lang}]: {n_alias}/{len(entries)} Titel offline gegen "
          f"MAL/AniList-Indizes aufgeloest (mal_id/anilist_id/original_title)")
    sp = snap_path(lang)
    delta = diff(entries, meta, sp)

    changes = {}
    if CHANGES_PATH.exists():
        try:
            changes = json.loads(CHANGES_PATH.read_text(encoding="utf-8"))
        except Exception:
            changes = {}
    changes[f"webtoon_{lang}"] = delta
    CHANGES_PATH.write_text(
        json.dumps(changes, ensure_ascii=False, indent=1),
        encoding="utf-8")

    print(f"WEBTOON-Katalog ({lang}, sort={args.sort}): {len(entries)} Titel "
          f"aus {len(raw_by_genre)} Genres; neu: {len(delta['new'])}, "
          f"entfernt: {len(delta['removed'])}, geaendert: {len(delta['changed'])}, "
          f"Genre-Fehler: {len(errors)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
