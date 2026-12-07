#!/usr/bin/env python3
"""Búsqueda online de géneros musicales (Deezer / iTunes, sin API key).

- Proveedor principal: Deezer (devuelve géneros a nivel de álbum).
- Proveedor alternativo: iTunes Search API.
- Caché en SQLite para no repetir consultas.
- Si una petición falla (red, 403/429...) *no* se cachea el resultado, para
  poder reintentarla más adelante.
"""

import json
import re
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple


def _normalize(text: str) -> str:
    """Normaliza texto para comparar artista/título."""
    text = unicodedata.normalize('NFKD', text or '')
    text = text.encode('ascii', 'ignore').decode('ascii')
    text = text.lower()
    # Quitar aclaraciones frecuentes que no aportan a la identificación
    text = re.sub(r'\((?:feat|ft|with|con|remaster|remix|version|edit)[^)]*\)', ' ', text)
    text = re.sub(r'\[(?:feat|ft|with|con)[^\]]*\]', ' ', text)
    text = re.sub(r'[^a-z0-9]+', ' ', text)
    return ' '.join(text.split())


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # Una coincidencia por contención (p. ej. título + "remastered") es buena
    if a in b or b in a:
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


class GenreLookup:
    """Consulta el género de una canción online y lo cachea en SQLite."""

    DEEZER_SEARCH = 'https://api.deezer.com/search'
    DEEZER_ALBUM = 'https://api.deezer.com/album/{}'
    ITUNES_SEARCH = 'https://itunes.apple.com/search'

    def __init__(self, db_path: str, config: Optional[Dict] = None):
        self.config = config or {}
        enrich_cfg = self.config.get('enrichment', {}) or {}
        self.db_path = db_path
        self.provider = str(enrich_cfg.get('provider', 'deezer')).lower()
        self.delay = float(enrich_cfg.get('request_delay', 0.2))
        self.timeout = float(enrich_cfg.get('timeout', 15))
        self.country = enrich_cfg.get('country', 'US')
        self.max_retries = int(enrich_cfg.get('max_retries', 4))
        self.conn = sqlite3.connect(self.db_path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA busy_timeout = 30000')
        self._create_cache_table()
        self._last_request = 0.0

    # ------------------------------------------------------------------ caché
    def _create_cache_table(self):
        self.conn.execute('''
            CREATE TABLE IF NOT EXISTS genre_lookup_cache (
                artist_key TEXT NOT NULL,
                title_key TEXT NOT NULL,
                artist TEXT,
                title TEXT,
                genre TEXT,
                source TEXT,
                matched_artist TEXT,
                matched_title TEXT,
                confidence REAL,
                found INTEGER DEFAULT 0,
                queried_at TEXT,
                PRIMARY KEY (artist_key, title_key)
            )
        ''')
        self.conn.commit()

    def _get_cached(self, artist_key: str, title_key: str):
        row = self.conn.execute(
            'SELECT genre, found FROM genre_lookup_cache WHERE artist_key = ? AND title_key = ?',
            (artist_key, title_key)
        ).fetchone()
        if row is None:
            return False, None
        return True, (row['genre'] if row['found'] else None)

    def _store_cache(self, artist_key, title_key, artist, title, genre,
                     matched_artist='', matched_title='', confidence=0.0):
        self.conn.execute('''
            INSERT OR REPLACE INTO genre_lookup_cache
                (artist_key, title_key, artist, title, genre, source,
                 matched_artist, matched_title, confidence, found, queried_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            artist_key, title_key, artist, title, genre, self.provider,
            matched_artist, matched_title, confidence, 1 if genre else 0,
            datetime.now().isoformat()
        ))
        self.conn.commit()

    # -------------------------------------------------------------- peticiones
    def _throttle(self):
        elapsed = time.time() - self._last_request
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request = time.time()

    def _get_json(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'create_playlist/1.0 (genre enrichment)',
            'Accept': 'application/json',
        })
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.load(resp)

    def _request_with_retry(self, url: str) -> Tuple[Optional[dict], bool]:
        """Devuelve (datos, ok). En errores transitorios ok=False."""
        last_error = None
        for attempt in range(self.max_retries):
            self._throttle()
            try:
                return self._get_json(url), True
            except urllib.error.HTTPError as e:
                last_error = e
                if e.code in (403, 429, 503):
                    wait = 5 * (attempt + 1)
                    print(f'  [enrich] límite de la API ({e.code}); esperando {wait}s...')
                    time.sleep(wait)
                    continue
                print(f'  [enrich] error HTTP {e.code}')
                return None, False
            except Exception as e:
                last_error = e
                time.sleep(2 * (attempt + 1))
        print(f'  [enrich] petición fallida: {last_error}')
        return None, False

    # --------------------------------------------------------------- variantes
    @staticmethod
    def _primary_artist(artist: str) -> str:
        """Se queda con el primer artista de listas tipo 'A feat. B & C / D'."""
        first = re.split(r'\s*(?:feat\.?|ft\.?|with|&|,|/|;|\sx\s)\s*',
                         artist or '', flags=re.IGNORECASE)[0]
        return first.strip() or artist

    @staticmethod
    def _base_title(title: str) -> str:
        """Quita aclaraciones entre paréntesis/corchetes: '(Remix)', '[HQ]'..."""
        base = re.sub(r'[\(\[][^)\]]*[\)\]]', ' ', title or '')
        return ' '.join(base.split()).strip(' -')

    def _query_variants(self, artist: str, title: str):
        variants = []
        seen = set()
        primary = self._primary_artist(artist)
        base = self._base_title(title) or title
        for a, t in (
            (artist, title),
            (primary, title),
            (primary, base),
            (artist, base),
        ):
            a = (a or '').strip()
            t = (t or '').strip()
            key = (a.lower(), t.lower())
            if a and t and key not in seen:
                seen.add(key)
                variants.append((a, t))
        return variants

    # ---------------------------------------------------------------- Deezer
    def _deezer_search(self, term: str) -> Tuple[List[dict], bool]:
        query = urllib.parse.urlencode({'q': term, 'limit': 10})
        data, ok = self._request_with_retry(f'{self.DEEZER_SEARCH}?{query}')
        if not ok or not data:
            return [], ok
        return data.get('data', []) or [], True

    def _deezer_album_genres(self, album_id) -> Tuple[List[str], bool]:
        if not album_id:
            return [], True
        data, ok = self._request_with_retry(self.DEEZER_ALBUM.format(album_id))
        if not ok or not data:
            return [], ok
        genres = []
        for item in (data.get('genres', {}) or {}).get('data', []) or []:
            name = (item.get('name') or '').strip()
            if name:
                genres.append(name)
        return genres, True

    def _lookup_deezer(self, artist: str, title: str,
                       title_key: str, artist_key: str) -> Tuple[Optional[str], bool, str, str, float]:
        candidates = []
        any_ok = False

        for q_artist, q_title in self._query_variants(artist, title):
            q_title_key = _normalize(q_title)
            q_artist_key = _normalize(q_artist)
            results, ok = self._deezer_search(f'{q_artist} {q_title}')
            any_ok = any_ok or ok
            for item in results:
                cand_title = item.get('title') or ''
                cand_artist = (item.get('artist') or {}).get('name') or ''
                title_sim = _similarity(q_title_key, _normalize(cand_title))
                artist_sim = _similarity(q_artist_key, _normalize(cand_artist))
                score = 0.7 * title_sim + 0.3 * artist_sim
                if title_sim >= 0.8 and score >= 0.6:
                    candidates.append({
                        'score': score,
                        'title_sim': title_sim,
                        'item': item,
                        'artist': cand_artist,
                        'title': cand_title,
                    })
            # Si ya hay una coincidencia clara, no seguir probando variantes
            if candidates and max(c['title_sim'] for c in candidates) >= 0.9:
                break

        if not candidates:
            return None, any_ok, '', '', 0.0

        candidates.sort(key=lambda c: c['score'], reverse=True)
        for cand in candidates[:3]:
            album_id = (cand['item'].get('album') or {}).get('id')
            genres, ok = self._deezer_album_genres(album_id)
            any_ok = any_ok or ok
            if genres:
                genre = ', '.join(dict.fromkeys(genres))
                return genre, True, cand['artist'], cand['title'], cand['score']

        # Hubo coincidencia de canción pero el álbum no tenía géneros
        best = candidates[0]
        return None, any_ok, best['artist'], best['title'], best['score']

    # ---------------------------------------------------------------- iTunes
    def _lookup_itunes(self, artist: str, title: str,
                       title_key: str, artist_key: str) -> Tuple[Optional[str], bool, str, str, float]:
        any_ok = False
        best = None
        best_score = 0.0
        best_title_sim = 0.0

        for q_artist, q_title in self._query_variants(artist, title):
            query = urllib.parse.urlencode({
                'term': f'{q_artist} {q_title}', 'entity': 'song', 'limit': 10,
                'country': self.country,
            })
            data, ok = self._request_with_retry(f'{self.ITUNES_SEARCH}?{query}')
            any_ok = any_ok or ok
            q_title_key = _normalize(q_title)
            q_artist_key = _normalize(q_artist)
            for item in (data or {}).get('results', []):
                genre = (item.get('primaryGenreName') or '').strip()
                if not genre:
                    continue
                cand_artist = item.get('artistName') or ''
                cand_title = item.get('trackName') or ''
                title_sim = _similarity(q_title_key, _normalize(cand_title))
                artist_sim = _similarity(q_artist_key, _normalize(cand_artist))
                score = 0.7 * title_sim + 0.3 * artist_sim
                if score > best_score:
                    best_score = score
                    best_title_sim = title_sim
                    best = (genre, cand_artist, cand_title, score)
            if best and best_title_sim >= 0.9:
                break

        if best and best_title_sim >= 0.8 and best_score >= 0.6:
            return best[0], True, best[1], best[2], best[3]
        return None, any_ok, '', '', best_score

    # ------------------------------------------------------------------- API
    def lookup(self, artist: str, title: str) -> Optional[str]:
        """Devuelve el género (puede ser una lista separada por comas) o None."""
        if not artist or not title:
            return None

        artist = artist.strip()
        title = title.strip()
        artist_key = _normalize(artist)
        title_key = _normalize(title)
        if not artist_key or not title_key:
            return None

        cached, value = self._get_cached(artist_key, title_key)
        if cached:
            return value

        if self.provider == 'itunes':
            genre, ok, m_artist, m_title, score = self._lookup_itunes(
                artist, title, title_key, artist_key)
        else:
            genre, ok, m_artist, m_title, score = self._lookup_deezer(
                artist, title, title_key, artist_key)

        # Solo cachear si hubo al menos una respuesta válida de la API. Si todo
        # falló por red/límite, se reintentará en la próxima ejecución.
        if ok:
            self._store_cache(artist_key, title_key, artist, title, genre,
                              m_artist, m_title, score)
        return genre

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None
