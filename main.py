#!/usr/bin/env python3
"""CLI para analizar la música y generar playlists.

Toda la lógica está en ``pipeline.py``; aquí solo se leen las rutas del YAML,
se muestra el progreso por consola y se imprime el resumen final.
"""

import sys

import yaml

from pipeline import CONFIG_PATH, run_pipeline


def _log(message, level='info'):
    print(f'[{level}] {message}')


def _progress(done, total, message=None):
    if message:
        print(f'  [{done}/{total}] {message}')


def main():
    print('=' * 60)
    print('Sistema de Análisis Musical y Generación de Playlists')
    print('=' * 60)

    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f) or {}
    except OSError as e:
        print(f'No se pudo leer {CONFIG_PATH}: {e}', file=sys.stderr)
        return 1

    music_dir = config.get('music_directory', 'music/')
    output_dir = (config.get('output') or {}).get('base_path', 'music/playlist-dinamic/')

    try:
        result = run_pipeline(music_dir, output_dir, log=_log, progress=_progress)
    except Exception as e:
        print(f'Error durante el procesamiento: {e}', file=sys.stderr)
        return 1

    print('\n' + '=' * 60)
    print('RESUMEN')
    print('=' * 60)
    print(f'Archivos procesados: {result["files_processed"]}')
    print(f'Playlists creadas:   {result["playlists_created"]}')
    print('¡Proceso completado con éxito!')
    return 0


if __name__ == '__main__':
    sys.exit(main())
