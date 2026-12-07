#!/usr/bin/env python3
"""Enriquece el género de las canciones usando iTunes y regenera playlists.

Uso:
    python3 enrich_genres.py                 # enriquece todo lo que falte y regenera
    python3 enrich_genres.py --limit 20      # prueba con 20 canciones
    python3 enrich_genres.py --no-reclassify # solo enriquece, no regenera
"""

import argparse
import json
import os
import re
import sqlite3

import yaml

from classifier import MusicClassifier
from genre_lookup import GenreLookup
from music_analyzer import AudioAnalyzer
from playlist_generator import PlaylistGenerator
from database import MusicDatabase

CONFIG_PATH = "config/config.yaml"


def load_config(config_path: str = CONFIG_PATH) -> dict:
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def row_to_features(row: dict) -> dict:
    """Convierte una fila de audio_analysis en el dict de features del clasificador."""
    def num(key, default=0):
        value = row.get(key)
        return default if value is None else value

    return {
        'filepath': row.get('filepath', ''),
        'filename': row.get('filename', ''),
        'duration': num('duration'),
        'valence': num('valence'),
        'energy': num('energy'),
        'acousticness': num('acousticness'),
        'instrumentalness': num('instrumentalness'),
        'liveness': num('liveness'),
        'danceability': num('danceability'),
        'tempo': num('tempo'),
        'loudness': num('loudness'),
        'key': num('key'),
        'mode': num('mode'),
        'time_signature': num('time_signature'),
        'year': num('year'),
        'genre': row.get('genre') or '',
        'genres': row.get('genres') or '',
        'bpm': num('bpm'),
        'tonality': num('tonality'),
    }


def _clean_pair(artist, title):
    """Limpia artista/título para una búsqueda online.

    - Quita el prefijo del artista repetido en el título.
    - Elimina paréntesis/corchetes (Remix, Visualizer, IDs de YouTube...).
    Devuelve (artist, title) o None si no son utilizables.
    """
    artist = (artist or '').strip()
    title = (title or '').strip()
    if not artist or not title:
        return None

    # Título que empieza por el propio artista: "Delgao - ESTRELLA" -> "ESTRELLA"
    if title.lower().startswith(artist.lower()):
        rest = title[len(artist):].lstrip(' -–—')
        if rest:
            title = rest

    title = re.sub(r'[\(\[][^)\]]*[\)\]]', ' ', title)
    title = re.sub(r'\s+', ' ', title).strip(' -_')
    if not title:
        return None
    return artist, title


def enrich_missing(config_path: str = CONFIG_PATH, limit=None):
    """Consulta online el género de las canciones que no lo tienen."""
    config = load_config(config_path)
    db_path = config.get('database', {}).get('path', 'music_database.db')

    analyzer = AudioAnalyzer(config_path)
    lookup = GenreLookup(db_path, config)

    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout = 30000')
    rows = conn.execute(
        'SELECT filepath, filename, genre FROM audio_analysis'
    ).fetchall()

    targets = [r for r in rows if not (r['genre'] or '').strip()]
    print(f'Canciones sin género: {len(targets)}')

    looked = 0
    updated = 0
    skipped = 0

    try:
        for row in targets:
            if limit is not None and looked >= limit:
                break

            filepath = row['filepath']
            if not os.path.exists(filepath):
                alt = os.path.join(os.getcwd(), filepath)
                if os.path.exists(alt):
                    filepath = alt
                else:
                    skipped += 1
                    continue

            tags = analyzer._extract_metadata_from_tags(filepath)
            fallback = analyzer._extract_filename_metadata(filepath)

            pairs = []
            for candidate in (
                _clean_pair(tags.get('artist'), tags.get('title')),
                _clean_pair(fallback.get('artist'), fallback.get('title')),
            ):
                if candidate and candidate not in pairs:
                    pairs.append(candidate)

            if not pairs:
                skipped += 1
                continue

            genre = None
            for lookup_artist, lookup_title in pairs:
                genre = lookup.lookup(lookup_artist, lookup_title)
                if genre:
                    break
            looked += 1

            if genre:
                conn.execute(
                    'UPDATE audio_analysis SET genre = ?, genres = ? WHERE filepath = ?',
                    (genre, genre, row['filepath'])
                )
                # Confirmar ya para no bloquear la conexión de la caché de género
                conn.commit()
                updated += 1

            if looked % 20 == 0:
                conn.commit()
                print(f'  {looked}/{len(targets)} consultadas · {updated} con género')

        conn.commit()
    finally:
        conn.close()
        lookup.close()

    print(f'Consultadas: {looked} · actualizadas: {updated} · omitidas: {skipped}')
    return looked, updated, skipped


def rebuild_classifications_and_playlists(config_path: str = CONFIG_PATH):
    """Reclasifica todo desde la BD y regenera las playlists."""
    config = load_config(config_path)
    classifier = MusicClassifier(config_path)
    generator = PlaylistGenerator(config_path)
    database = MusicDatabase(config_path)

    rows = database.get_all_analyses()
    classifications = []
    for row in rows:
        classification = classifier.classify_song(row_to_features(row))
        classifications.append(classification)
        database.save_classification(classification.filepath, {
            'filepath': classification.filepath,
            'filename': classification.filename,
            'mood_category': json.dumps(classification.mood_categories, ensure_ascii=False),
            'activity_category': json.dumps(classification.activity_categories, ensure_ascii=False),
            'decade_category': json.dumps(classification.decade_categories, ensure_ascii=False),
            'genre_combination': json.dumps(classification.genre_combinations, ensure_ascii=False),
            'confidence': classification.confidence,
        })

    playlists = generator.generate_all_playlists(classifications)
    for playlist_path in playlists:
        song_count = 0
        try:
            with open(playlist_path, 'r', encoding='utf-8') as pf:
                song_count = sum(
                    1 for line in pf
                    if line.strip() and not line.lstrip().startswith('#')
                )
        except OSError:
            pass
        database.save_playlist({
            'playlist_name': os.path.basename(playlist_path),
            'playlist_path': playlist_path,
            'category': os.path.dirname(playlist_path),
            'song_count': song_count,
        })

    database.close()
    print(f'Reclasificadas {len(classifications)} canciones · {len(playlists)} playlists')
    return len(classifications), len(playlists)


def main():
    parser = argparse.ArgumentParser(description='Enriquece géneros online y regenera playlists')
    parser.add_argument('--config', default=CONFIG_PATH)
    parser.add_argument('--limit', type=int, default=None,
                        help='máximo de canciones a consultar (para pruebas)')
    parser.add_argument('--no-enrich', action='store_true', help='no consultar online')
    parser.add_argument('--no-reclassify', action='store_true', help='no regenerar playlists')
    args = parser.parse_args()

    if not args.no_enrich:
        enrich_missing(args.config, limit=args.limit)

    if not args.no_reclassify:
        rebuild_classifications_and_playlists(args.config)


if __name__ == '__main__':
    main()
