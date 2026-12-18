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

v2 (01.12.2026):
- Delta-Entlastung: "changed" vergleicht nur strukturelle Felder
  (alles ausser likes/sections) - Likes erzeugen kein Delta-Rauschen mehr.
- Pro Titel (Detail-Abruf der Titel-Seite, 1 Request/Titel, rotierendes Subset
  --details-every N, Default 4 = KW%N; 1 = alle, 0 = aus):
  episodes (episodeMeta.totalEpisodeCount), tags (tag.tagList), synopsis,
  completed (aus titleStatusString), access ("free" wenn preview==total,
  sonst "unknown" - Pass/Coinunterscheidung steckt nicht im oeffentlichen
  Payload, siehe Doku), origin ("original" - Genre-Listen = Originals;
  Canvas wird separat geharvestet und ist hier nicht enthalten),
  title_status (Roh-String), free_preview (previewProductEpisodeCount).
  Detail-Endpunkt: m.webtoons.com/{lang}/{genre}/{group}/list?title_no=N
  -> window.__titleHomeState__.dto (servergerendert, kein Login).
- Snapshot-Grenze ~2 MB je Sprache: ab Ueberschreitung landen synopsis/tags
  in webtoon_details_{lang}.json, Haupt-Snapshot traegt nur has_details.
- Slim-Index: abo_snapshots/webtoon_index_{language}.json
  (norm_title -> title, title_no, genre, status, mal_id, anilist_id,
  episodes, free_episodes, access, origin, completed).
- v3: free_episodes (numerisch, aus previewProductEpisodeCount) in Entry +
  Slim-Index; access = "free" wenn free_episodes == episodes, sonst
  "partial (N/M)" ("unknown" ohne Detail-DTO). free_episodes ist
  strukturell -> landet automatisch im changed-Delta (Access-Rollcheck).
- v3: webtoon_reading.json - WEBTOON-Titel mit MAL-Status "reading"
  (mal_manga_index.json) aus beiden Sprach-Snapshots, kompaktes Format
  fuer den Release-Radar im MAL-Abgleich.
- v5: Slim-Deltas — "new" nur mit Slim-Feldern, "changed" nur paarweise
  Feld-Diffs (Feld muss in beiden Staenden vorhanden sein, rotations-robust
  gegen --details-every; synopsis/tags nie im Vergleich). webtoon_changes.json
  wird je Lauf komplett neu geschrieben (keine Akkumulation), Groessen-Warnung
  bei > 1,5 MB nach dem Schreiben von webtoon_changes.json / abo_changes.json.
- v6 (18.12.2026): Synopsen-Slim-Index webtoon_synopsis_index_{lang}.json —
  reine Abfragedatei fuer Work-Sessions (webtoon_details_*.json liegt ueber
  der ~1-MB-Connector-Grenze). Pro Titel NUR title_no + synopsis (HTML-Tags
  gestrippt, Zeichen-Cap adaptiv 600/400/300/200, erstes Cap unter dem
  900-KB-Budget gewinnt; kompakt serialisiert). KEINE Tags/Episoden.
  Emission direkt nach dem Detail-Schritt aus dem Speicher (vor diff(), das
  synopsis/tags bei >2-MB-Snapshot in die Details-Datei verschiebt).
  Wird NICHT in abo_changes.json / webtoon_changes.json gedifft.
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


def fetch_title_dto(lang, genre_seo, group, title_no, delay):
    """Titel-Detail (servergerendertes HTML der m-Site) -> dto-Felder.
    1 Request pro Titel. Liefert None bei Fehler (wird gezaehlt, nicht geworfen)."""
    url = f"https://{HOST}/{lang}/{genre_seo}/{group}/list?title_no={title_no}"
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        "Referer": f"https://{HOST}/{lang}/genres/{genre_seo}",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        html_text = resp.read().decode("utf-8", errors="replace")
    i = html_text.find("window.__titleHomeState__")
    if i < 0:
        raise ValueError("kein __titleHomeState__ auf der Titel-Seite")
    raw = html_text[i:]
    di = raw.find("dto:") + 4
    dto, _ = json.JSONDecoder().raw_decode(raw[di:].lstrip())
    t = dto.get("title") or {}
    em = dto.get("episodeMeta") or {}
    total = em.get("totalEpisodeCount")
    preview = t.get("previewProductEpisodeCount")
    status_str = t.get("titleStatusString") or ""
    low = status_str.casefold()
    if any(x in low for x in ("completed", "abgeschlossen", "완결", "完結")):
        completed = True
    elif status_str:
        completed = False
    else:
        completed = None
    # v4-Korrektur: previewProductEpisodeCount ist NICHT die Gratis-Zahl, sondern
    # die Marketing-Preview. App-Stichprobe (CFC 9673: 50/50 frei, erst Folge 51
    # per Coins): bei Originals ohne completeSaleTitle sind ALLE veroeffentlichten
    # Folgen gratis; nur completeSaleTitle=True (Komplettkauf) ist bezahlt.
    if total is not None:
        free = (preview or 0) if t.get("completeSaleTitle") else total
        access = "free" if free >= total else f"partial ({free}/{total})"
    else:
        free = None
        # Pass-vs-Coins ist im oeffentlichen Titel-Payload nicht enthalten
        # (kommt erst im Viewer/Login) -> nicht raten, siehe Doku.
        access = "unknown"
    return {
        "episodes": total,
        "free_episodes": free,   # v4: alle released Folgen gratis, ausser completeSaleTitle
        "tags": (dto.get("tag") or {}).get("tagList") or [],
        "synopsis": t.get("synopsis"),
        "completed": completed,
        "access": access,            # "free" | "partial (N/M)" | "unknown"
        "origin": "original",   # Genre-Listen = Originals; Canvas separat
        "title_status": status_str or None,
    }


def details_due(title_no, every, week):
    """Rotierendes Subset: title_no % every == week % every."""
    if every <= 1:
        return every == 1
    return title_no % every == week % every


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
                    "synopsis": t.get("synopsis"),   # Listen-API; Detail-DTO ueberschreibt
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
    vorhandenen Indizes (mal_alias_index.json, mal_manga_index.json Titelliste,
    anilist_dump.json). Komplett OFFLINE, keine Web-Lookups."""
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
    p = REPO / "mal_manga_index.json"   # v4: Titelliste der eigenen MAL-Liste
    if p.exists():
        try:
            for e in json.loads(p.read_text(encoding="utf-8")).get("list", []):
                n = norm_title(e.get("title"))
                if n and e.get("id") is not None:
                    idx.setdefault(n, {"mal_id": str(e["id"]),
                                        "original_title": e.get("title")})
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
    URL-Slug. v4-Härtung: schwache Treffer (Alias normiert auf <=1 kurzes Wort,
    z. B. 'deep') nur als match_quality="unsafe" ohne mal_id/anilist_id —
    keine blinde Uebernahme (Kollision DEEP 364 -> MAL 145375)."""
    n = 0
    for e in entries.values():
        cands = [e.get("title"),
                 e.get("title_en") or e.get("title_de"),
                 (e.get("slug") or "").replace("-", " ") or None]
        for c in cands:
            nrm = norm_title(c)
            if not nrm or nrm not in alias_idx:
                continue
            hit = alias_idx[nrm]
            words = nrm.split()
            if len(words) <= 1 and len(nrm) <= 8:
                e["match_quality"] = "unsafe"   # schwacher Treffer, keine IDs
                e.pop("mal_id", None)            # v4: falsche Alt-Verknuepfung verwerfen
                e.pop("anilist_id", None)
            else:
                for k, v in hit.items():
                    e.setdefault(k, v)
                e["match_quality"] = "exact"
                n += 1
            break
    return n


def carry_over_aliases(entries, sp):
    """v4: persistente Anreicherung — mal_id/anilist_id/original_title/
    match_quality aus dem Vor-Snapshot uebernehmen (Key: title_no), wenn im
    aktuellen Lauf keiner gesetzt wurde. Einmal ermittelt bleibt erhalten."""
    if not sp.exists():
        return 0
    try:
        old = json.loads(sp.read_text(encoding="utf-8")).get("entries", {})
    except Exception:
        return 0
    old_by_no = {e.get("title_no"): e for e in old.values()}
    n = 0
    for e in entries.values():
        o = old_by_no.get(e.get("title_no"))
        if not o:
            continue
        unsafe = e.get("match_quality") == "unsafe"
        for k in ("mal_id", "anilist_id", "original_title", "match_quality"):
            if unsafe and k in ("mal_id", "anilist_id", "original_title"):
                continue   # v4: unsafe-Treffer ueberschreibt keine alte (ggf. falsche) ID
            if k not in e and k in o:
                e[k] = o[k]
                n += 1
    return n


# v5: Slim-Felder fuer Deltas (identisch zum Slim-Index webtoon_index_*.json).
# synopsis/tags sind reine Detail-Payload (webtoon_details_*.json) und werden
# NIEMALS im changed-Vergleich beruecksichtigt.
SLIM_FIELDS = ("title", "title_no", "genre", "status", "mal_id",
               "anilist_id", "episodes", "free_episodes", "access",
               "origin", "completed")


def slim_view(e):
    """Nur Slim-Felder eines Entries (fehlende Felder weglassen)."""
    return {f: e[f] for f in SLIM_FIELDS if f in e}


def slim_field_diffs(old_e, new_e):
    """v5: paarweise Feld-Diffs NUR ueber Slim-Felder, und nur wenn das Feld
    in BEIDEN Staenden vorhanden ist. Felder, die wegen der rotierenden
    Detail-Subset-Rotation (--details-every) in old ODER new fehlen, erzeugen
    KEIN changed-Event und werden still ignoriert. Liefert {} bei Gleichstand."""
    diffs = {}
    for f in SLIM_FIELDS:
        if f in old_e and f in new_e and old_e[f] != new_e[f]:
            diffs[f] = {"old": old_e[f], "new": new_e[f]}
    return diffs


# v6: Synopsen-Slim-Index — Cap-Stufen (erstes Cap unter dem Budget gewinnt)
# und Zielgroesse deutlich unter der ~1-MB-Connector-Grenze.
SYNOPSIS_CAPS = (600, 400, 300, 200)
SYNOPSIS_BUDGET = 900_000


def strip_html(s):
    """HTML-Tags entfernen, Entities dekodieren, Whitespace kollabieren."""
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def write_synopsis_index(lang, entries):
    """v6: abo_snapshots/webtoon_synopsis_index_{lang}.json schreiben.
    Key = norm_title (identische Normierung wie webtoon_index_{lang}.json),
    Wert = {title_no, synopsis (gestrippt, gekappt)}. Reine Abfragedatei,
    landet NICHT in den Deltas. Liefert (anzahl, bytes, cap)."""
    raw = {nk: (e.get("title_no"), strip_html(e.get("synopsis")))
           for nk, e in entries.items() if e.get("synopsis")}
    path = SNAP_DIR / f"webtoon_synopsis_index_{lang}.json"
    cap = SYNOPSIS_CAPS[0]
    size = 0
    for cap in SYNOPSIS_CAPS:
        doc = {
            "generated_at": datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"),
            "source": "webtoons",
            "language": lang,
            "note": ("Synopsen-Slim-Index (norm_title -> title_no/synopsis); "
                     "reine Abfragedatei, NICHT in abo_changes.json gedifft. "
                     "HTML gestrippt, Cap %d Zeichen; kompakt serialisiert, "
                     "damit der Connector-Abruf unter ~1 MB bleibt. "
                     "Volltext/Tags -> webtoon_details_%s.json" % (cap, lang)),
            "synopsis_cap": cap,
            "count": len(raw),
            "entries": {nk: {"title_no": tno, "synopsis": s[:cap]}
                        for nk, (tno, s) in raw.items()},
        }
        text = json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n"
        size = len(text.encode("utf-8"))
        if size <= SYNOPSIS_BUDGET:
            break
    path.write_text(text, encoding="utf-8")
    if size > SYNOPSIS_BUDGET:
        print(f"WARNUNG: webtoon_synopsis_index_{lang}.json ist "
              f"{size/1_000:.0f} KB gross (> {SYNOPSIS_BUDGET/1_000:.0f} KB "
              f"Budget) auch mit Cap {cap} — Connector-Abruf riskant!")
    return len(raw), size, cap


def check_file_size(path, label, limit=1_500_000):
    """v5: Sicherheitsschutz — Dateigroesse nach dem Schreiben pruefen und bei
    Ueberschreitung eine klare Warnung ausgeben, damit Wachstum frueh auffaellt."""
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size > limit:
        print(f"WARNUNG: {label} ist {size/1_000_000:.2f} MB gross "
              f"(> {limit/1_000_000:.1f} MB Limit) — Delta waechst unerwartet!")


def write_reading_watch():
    """abo_snapshots/webtoon_reading.json: norm_title -> {title, title_no,
    language, episodes, free_episodes, updated, url} fuer alle WEBTOON-Titel,
    deren mal_id in mal_manga_index.json den Status "reading" hat.
    Liest beide Sprach-Snapshots von Disk (de zuletzt -> gewinnt bei norm-Kollision)."""
    reading_ids = set()
    p = REPO / "mal_manga_index.json"
    if p.exists():
        try:
            for e in json.loads(p.read_text(encoding="utf-8")).get("list", []):
                if e.get("status") == "reading" and e.get("id") is not None:
                    reading_ids.add(str(e["id"]))
        except Exception:
            pass
    out = {}
    for l in ("en", "de"):
        sp = snap_path(l)
        if not sp.exists():
            continue
        try:
            for nk, e in json.loads(sp.read_text(encoding="utf-8")).get("entries", {}).items():
                if e.get("mal_id") and str(e["mal_id"]) in reading_ids:
                    out[nk] = {k: e[k] for k in
                               ("title", "title_no", "episodes", "free_episodes",
                                "updated", "url") if k in e}
                    out[nk]["language"] = l
        except Exception:
            pass
    doc = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "webtoons",
        "note": "WEBTOON-Titel mit MAL-Status reading (mal_manga_index.json)",
        "count": len(out),
        "entries": out,
    }
    (SNAP_DIR / "webtoon_reading.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8")
    return len(out)


def diff(entries, meta, sp):
    """Snapshot schreiben + SLIM-Delta gegen Vor-Snapshot.
    v5: Delta enthaelt nur Slim-Felder (wie der Slim-Index):
      "new":     {title: {slim-felder}}
      "changed": {title: {feld: {"old": x, "new": y}}} — nur paarweise
                 geaenderte Felder, nur wenn in BEIDEN Staenden vorhanden
                 (rotations-robust gegen das Detail-Subset), ohne synopsis/tags.
      "removed": [title, ...]"""
    old_entries = {}
    if sp.exists():
        try:
            old = json.loads(sp.read_text(encoding="utf-8"))
            old_entries = old.get("entries", {})
        except Exception:
            old_entries = {}
    new = sorted(t for t in entries if t not in old_entries)
    removed = sorted(t for t in old_entries if t not in entries)
    changed = {}
    for t in sorted(entries):
        if t not in old_entries:
            continue
        fd = slim_field_diffs(old_entries[t], entries[t])
        if fd:
            changed[t] = fd
    snapshot = dict(meta)
    snapshot["count"] = len(entries)
    snapshot["entries"] = entries
    SNAP_DIR.mkdir(exist_ok=True)
    sp.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8")
    # Snapshot-Grenze ~2 MB: synopsis/tags -> webtoon_details_{lang}.json
    details_path = SNAP_DIR / f"webtoon_details_{meta['language']}.json"
    raw = sp.read_text(encoding="utf-8")
    if len(raw.encode("utf-8")) > 2_000_000:
        details = {}
        for nk, e in entries.items():
            if "synopsis" in e or "tags" in e:
                details[nk] = {k: e.pop(k) for k in ("synopsis", "tags")
                               if k in e}
        snapshot["has_details"] = True
        sp.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=1, sort_keys=True),
            encoding="utf-8")
        details_path.write_text(
            json.dumps({"generated_at": meta["generated_at"],
                         "source": "webtoons", "language": meta["language"],
                         "entries": details},
                        ensure_ascii=False, indent=1, sort_keys=True),
            encoding="utf-8")
    elif details_path.exists():
        details_path.unlink()
    return {
        "new": {t: slim_view(entries[t]) for t in new},
        "removed": removed,
        "changed": changed,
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
    ap.add_argument("--details-every", type=int, default=4,
                    help="Detail-Abruf (Titel-Seite) nur fuer title_no %% N == KW %% N; "
                         "1 = alle Titel, 0 = aus (Default 4, rotierendes Subset)")
    ap.add_argument("--details-titles", default="",
                    help="Komma-Liste title_nos, die ZUSATZLICH zum Subset Details "
                         "bekommen (z. B. '9673,3537' fuer Gegenproben)")
    args = ap.parse_args()
    forced = {int(x) for x in args.details_titles.split(",") if x.strip().isdigit()}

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
    n_carry = carry_over_aliases(entries, snap_path(lang))
    print(f"webtoon[{lang}]: {n_carry} Alias-Felder aus Vor-Snapshot uebernommen")

    # v2: Detail-Abruf (Titel-Seite) auf rotierendem Subset
    week = datetime.now(timezone.utc).isocalendar().week
    n_det = n_det_err = 0
    if args.details_every > 0 or forced:
        for e in entries.values():
            tno = e.get("title_no")
            if not isinstance(tno, int):
                continue
            if tno not in forced and not details_due(tno, args.details_every, week):
                continue
            m = re.search(r"webtoons\.com/\w+/([^/]+)/([^/]+)/list", e.get("url") or "")
            if not m:
                continue
            genre_seo, group = m.group(1), m.group(2)
            try:
                dto = fetch_title_dto(lang, genre_seo, group, tno, args.delay)
                e.update({k: v for k, v in dto.items() if v is not None})
                n_det += 1
            except Exception as ex:
                n_det_err += 1
            time.sleep(args.delay)
        print(f"webtoon[{lang}]: Detail-Abruf {n_det} Titel "
              f"(Subset 1/{args.details_every}, KW {week}), Fehler: {n_det_err}")

    # v2: Slim-Index webtoon_index_{lang}.json (Felder identisch zum Delta, v5)
    index = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "webtoons",
        "language": lang,
        "count": len(entries),
        "entries": {nk: slim_view(e) for nk, e in entries.items()},
    }
    (SNAP_DIR / f"webtoon_index_{lang}.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8")
    # v6: Synopsen-Slim-Index direkt aus dem Speicher emissionieren — VOR
    # diff(), das synopsis/tags bei >2-MB-Snapshot in webtoon_details_*.json
    # verschiebt. Reine Abfragedatei, kein Delta in abo_changes.json.
    n_syn, syn_size, syn_cap = write_synopsis_index(lang, entries)
    print(f"webtoon[{lang}]: Synopsen-Index {n_syn} Titel, "
          f"{syn_size/1_000:.0f} KB (Cap {syn_cap}) -> "
          f"webtoon_synopsis_index_{lang}.json")
    sp = snap_path(lang)
    delta = diff(entries, meta, sp)

    # v3: Reading-Watch - WEBTOON-Titel mit MAL-Status "reading" aus BEIDEN
    # Snapshots (de+en auf Disk) -> kompakte Datei fuer den Release-Radar.
    n_reading = write_reading_watch()
    print(f"webtoon: reading-watch {n_reading} Titel -> webtoon_reading.json")

    changes = {}
    if CHANGES_PATH.exists():
        try:
            changes = json.loads(CHANGES_PATH.read_text(encoding="utf-8"))
        except Exception:
            changes = {}
    changes[f"webtoon_{lang}"] = delta   # v5: Slim-Delta (gleich wie unten)
    CHANGES_PATH.write_text(
        json.dumps(changes, ensure_ascii=False, indent=1),
        encoding="utf-8")
    check_file_size(CHANGES_PATH, "abo_changes.json")

    # v5: schlankes Webtoon-Delta separat — wird je Lauf KOMPLETT NEU
    # geschrieben (kein Update auf den alten Stand, keine Akkumulation).
    # Keys: webtoon_de / webtoon_en — nach einem vollen de+en-Lauf sind beide
    # mit Slim-Deltas gefuellt.
    slim_changes_path = SNAP_DIR / "webtoon_changes.json"
    slim_changes = {"generated_at": meta["generated_at"], "source": "webtoons",
                    f"webtoon_{lang}": delta}
    slim_changes_path.write_text(
        json.dumps(slim_changes, ensure_ascii=False, indent=1),
        encoding="utf-8")
    check_file_size(slim_changes_path, "abo_snapshots/webtoon_changes.json")

    print(f"WEBTOON-Katalog ({lang}, sort={args.sort}): {len(entries)} Titel "
          f"aus {len(raw_by_genre)} Genres; neu: {len(delta['new'])}, "
          f"entfernt: {len(delta['removed'])}, geaendert: {len(delta['changed'])}, "
          f"Genre-Fehler: {len(errors)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
