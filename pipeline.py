#!/usr/bin/env python3
"""Pipeline compartido por la CLI (``main.py``) y la API web (``web_app.py``).

Contiene la lógica real: cargar configuración, analizar archivos, clasificar,
guardar en SQLite y generar playlists. No depende de Flask.
"""

import json
import os
from typing import Callable, Dict, List, Optional

import yaml

from music_analyzer import AudioAnalyzer
from classifier import MusicClassifier
from playlist_generator import PlaylistGenerator
from database import MusicDatabase

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, 'config', 'config.yaml')

DEFAULT_CONFIG = {
    'music_directory': 'music/',
    'output': {'base_path': 'music/playlist-dinamic/'},
    'min_songs_per_playlist': 3,
    'mood_categories': ['alegre', 'triste', 'melancolico', 'nostalgico',
                        'romantico', 'relajante', 'energetico'],
    'activity_categories': ['entrenamiento', 'conduccion', 'concentracion',
                            'trabajo', 'descanso', 'fiesta'],
    'decade_categories': ['1980s', '1990s', '2000s', '2010s', '2020s'],
    'genre_combinations': ['electronica_relajante', 'rock_energico',
                           'pop_nostalgico', 'hip_hop_entrenamiento'],
}

AUDIO_EXTENSIONS = ('.mp3', '.flac', '.wav', '.ogg')

LogFn = Callable[[str, str], None]
ProgressFn = Callable[[int, int, Optional[str]], None]


def load_config(config_arg: str, music_dir: str, output_dir: str) -> Dict:
    """Carga la config desde texto/ruta, el YAML del proyecto o los defaults.

    Prioridad: YAML pegado en la web > archivo indicado > ``config/config.yaml``
    > configuración mínima de respaldo. Las rutas siempre son las recibidas.
    """
    config_dict = None
    candidate = (config_arg or '').strip()

    if candidate:
        if os.path.exists(candidate) and len(candidate) < 500:
            try:
                with open(candidate, 'r', encoding='utf-8') as f:
                    config_dict = yaml.safe_load(f)
            except Exception:
                config_dict = None
        elif len(candidate) < 500_000:
            try:
                parsed = yaml.safe_load(candidate)
                if isinstance(parsed, dict):
                    config_dict = parsed
            except Exception:
                config_dict = None

    if not isinstance(config_dict, dict):
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                config_dict = yaml.safe_load(f)
        except Exception:
            config_dict = None

    if not isinstance(config_dict, dict):
        config_dict = dict(DEFAULT_CONFIG)

    config_dict['music_directory'] = music_dir
    output = config_dict.get('output')
    if not isinstance(output, dict):
        output = {}
    output['base_path'] = output_dir
    config_dict['output'] = output
    return config_dict


def collect_music_files(music_dir: str) -> List[str]:
    """Devuelve todos los archivos de audio bajo ``music_dir``."""
    music_files = []
    for root, _dirs, files in os.walk(music_dir):
        for filename in files:
            if filename.lower().endswith(AUDIO_EXTENSIONS):
                music_files.append(os.path.join(root, filename))
    return music_files


def extract_features(filepath: str, analyzer: AudioAnalyzer,
                     log: LogFn = print) -> Optional[Dict]:
    """Analiza un archivo y devuelve sus features, o ``None`` si falla."""
    try:
        metadata = analyzer.analyze_file(filepath) or {}
        if not metadata:
            log(f'  Sin metadatos para {filepath}', 'error')
            return None

        # analyze_file devuelve las features en la raíz; se soporta también
        # el formato anidado por compatibilidad.
        features = metadata.get('features') or metadata
        if 'filepath' not in features:
            features = {
                **features,
                'filepath': filepath,
                'filename': metadata.get('filename', os.path.basename(filepath)),
            }
        return features

    except Exception as e:
        log(f'  Error analizando {os.path.basename(filepath)}: {e}', 'error')
        return None


def _log_classification(features: Dict, classification, log: LogFn):
    """Registra una clasificación ya calculada."""
    log(
        f'  ↳ {features.get("filename") or os.path.basename(features.get("filepath", ""))} · '
        f'{float(features.get("duration") or 0):.0f}s · '
        f'{float(features.get("tempo") or 0):.0f} BPM · '
        f'{features.get("genre") or "sin género"} · '
        f'ánimo: {", ".join(classification.mood_categories) or "-"} · '
        f'actividad: {", ".join(classification.activity_categories) or "-"}',
        'file'
    )


def process_file(filepath: str, analyzer: AudioAnalyzer,
                 classifier: MusicClassifier, log: LogFn = print):
    """Analiza un archivo y devuelve su clasificación, o ``None`` si falla."""
    features = extract_features(filepath, analyzer, log=log)
    if not features:
        return None
    classification = classifier.classify_song(features)
    if classification:
        _log_classification(features, classification, log)
    return classification


def run_pipeline(music_dir: str, output_dir: str, config_arg: str = None,
                 log: LogFn = print, progress: ProgressFn = None) -> Dict:
    """Analiza la música, clasifica y genera playlists.

    ``log`` y ``progress`` son callbacks: la CLI imprime por consola y la web
    actualiza el estado del trabajo en segundo plano.
    """
    progress = progress or (lambda *args: None)
    config = load_config(config_arg, music_dir, output_dir)

    for directory in (music_dir, output_dir):
        if not os.path.exists(directory):
            os.makedirs(directory)
            log(f'Directorio creado: {directory}', 'info')

    analyzer = AudioAnalyzer(config_path=CONFIG_PATH)
    classifier = MusicClassifier(config_path=CONFIG_PATH)
    generator = PlaylistGenerator(config_path=CONFIG_PATH)
    database = MusicDatabase(config_path=CONFIG_PATH)

    # La web puede cambiar salida y límites sin editar el YAML.
    generator.output_path = output_dir
    generator.min_songs = config.get('min_songs_per_playlist', generator.min_songs)
    generator.max_songs = config.get('max_songs_per_playlist', generator.max_songs)

    music_files = collect_music_files(music_dir)
    if not music_files:
        raise ValueError(f'No se encontraron archivos de música en {music_dir}')

    # Un paso por archivo + guardar clasificaciones + generar y guardar playlists.
    total_steps = len(music_files) + 2
    step = 0

    log(f'Encontrados {len(music_files)} archivos de música en {music_dir}', 'info')
    progress(step, total_steps, 'Iniciando análisis...')

    classifications = []
    try:
        features_batch = []
        for index, filepath in enumerate(music_files, start=1):
            log(f'[{index}/{len(music_files)}] {os.path.basename(filepath)}', 'file')
            progress(step, total_steps,
                     f'Analizando {index}/{len(music_files)} · {os.path.basename(filepath)}')
            features = extract_features(filepath, analyzer, log=log)
            if features:
                features_batch.append(features)
            step += 1
            progress(step, total_steps, f'Analizados {index}/{len(music_files)}')

        # Canciones cuyo audio no se pudo decodificar: siguen en el lote
        # (sus metadatos pueden bastar para décadas/género) pero se avisa,
        # porque sin features de audio la clasificación queda incompleta.
        failed = [f for f in features_batch if f.get('analysis_error')]
        if failed:
            log(f'{len(failed)} canciones con error de análisis de audio '
                f'(p. ej. {os.path.basename(failed[0].get("filename", ""))})',
                'warning')

        # Clasificación en lote: permite relajar por categoría los umbrales
        # de las playlists que se quedan con pocas canciones.
        classifications = classifier.classify_songs(
            features_batch,
            min_songs=config.get('min_songs_per_playlist', 3),
        )
        features_by_path = {f.get('filepath'): f for f in features_batch}
        for classification in classifications:
            features = features_by_path.get(classification.filepath)
            if features:
                _log_classification(features, classification, log)

        log('Guardando clasificaciones en la base de datos...', 'info')
        progress(step, total_steps, 'Guardando clasificaciones...')
        for classification in classifications:
            database.save_classification(classification.filepath, {
                'filepath': classification.filepath,
                'filename': classification.filename,
                'mood_category': json.dumps(classification.mood_categories, ensure_ascii=False),
                'activity_category': json.dumps(classification.activity_categories, ensure_ascii=False),
                'decade_category': json.dumps(classification.decade_categories, ensure_ascii=False),
                'genre_combination': json.dumps(classification.genre_combinations, ensure_ascii=False),
                'confidence': classification.confidence,
            })
        step += 1
        progress(step, total_steps, 'Clasificaciones guardadas')

        log('Generando playlists...', 'info')
        progress(step, total_steps, 'Generando playlists...')
        playlists_created = generator.generate_all_playlists(classifications)
        step += 1
        progress(step, total_steps, f'Generadas {len(playlists_created)} playlists')

        for playlist_path in playlists_created:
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
            log(f'  · {os.path.basename(playlist_path)} ({song_count} canciones)', 'success')
        step += 1
        progress(step, total_steps, 'Playlists guardadas')

        result = {
            'success': True,
            'files_processed': len(classifications),
            'playlists_created': len(playlists_created),
            'coverage': generator.last_stats,
            'playlists': [
                {
                    'name': os.path.basename(path),
                    'path': path,
                    'category': os.path.dirname(path),
                }
                for path in playlists_created
            ],
        }

        stats = generator.last_stats or {}
        if stats:
            log(
                f'Cobertura: {stats["songs_with_category"]}/{stats["total_songs"]} '
                f'canciones asignadas ({stats["coverage_percent"]}%)',
                'info'
            )

        log(f'Proceso completado: {len(classifications)} canciones y '
            f'{len(playlists_created)} playlists.', 'success')
        progress(total_steps, total_steps, 'Completado')
        return result
    finally:
        database.close()
