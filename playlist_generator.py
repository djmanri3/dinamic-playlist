#!/usr/bin/env python3
"""Módulo de generación de playlists .m3u8."""

import os
import yaml
from typing import List
from pathlib import Path
from classifier import SongClassification


class PlaylistGenerator:
    """Clase para generar playlists organizadas por categorías."""
    
    def __init__(self, config_path: str = "config/config.yaml"):
        """Inicializa el generador de playlists."""
        self.config = self._load_config(config_path)
        self.min_songs = self.config.get("min_songs_per_playlist", 3)
        # Sin máximo por defecto: no se recortan canciones con afinidad válida.
        self.max_songs = self.config.get("max_songs_per_playlist", None)
        self.output_path = self.config["output"]["base_path"]
        self.last_counts = None
        self.last_stats = None
    
    def _load_config(self, config_path: str) -> dict:
        """Carga la configuración."""
        with open(config_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    @staticmethod
    def _affinity(classification: SongClassification, category_name: str) -> float:
        """Afinidad de una canción con la categoría (0 si no está medida)."""
        for prefix in ('mood', 'activity', 'decade', 'genre'):
            value = classification.affinity_scores.get(f'{prefix}:{category_name}')
            if value is not None:
                return float(value)
        return float(classification.confidence or 0.0) * 100.0

    def generate_playlist_from_classifications(
        self, 
        classifications: List[SongClassification],
        category_name: str,
        min_songs: int = None,
        max_songs: int = None
    ) -> str:
        """Genera una playlist desde una lista de clasificaciones."""
        
        # Filtrar canciones por categoría y eliminar duplicados por archivo
        category_songs = []
        seen = set()
        for classification in classifications:
            if not (
                category_name in classification.mood_categories
                or category_name in classification.activity_categories
                or category_name in classification.decade_categories
                or category_name in classification.genre_combinations
            ):
                continue
            key = classification.filepath or classification.filename
            if key in seen:
                continue
            seen.add(key)
            category_songs.append(classification)
        
        # Ordenar por afinidad real con la categoría (mayor primero)
        category_songs.sort(
            key=lambda x: self._affinity(x, category_name),
            reverse=True,
        )
        
        # Exigir un mínimo de canciones (no recortar las mejores)
        if min_songs is not None and len(category_songs) < min_songs:
            # Eliminar una playlist previa de esta categoría si quedó obsoleta
            stale = Path(self.output_path) / category_name / f"{category_name}.m3u8"
            if stale.exists():
                try:
                    stale.unlink()
                except OSError:
                    pass
            if self.last_counts is not None:
                self.last_counts[category_name] = 0
            return None
        
        # Limitar cantidad de canciones solo si se configuró un máximo
        if max_songs:
            category_songs = category_songs[:max_songs]
        
        # Generar archivo de playlist
        playlist_path = self._create_playlist_file(category_songs, category_name)

        if self.last_counts is not None:
            self.last_counts[category_name] = len(category_songs)
        
        return playlist_path
    
    def _create_playlist_file(self, songs: List[SongClassification], category_name: str) -> str:
        """Crea el archivo .m3u8 de la playlist."""
        
        # Verificar y crear el directorio de salida si no existe
        output_dir = Path(self.output_path)
        if not output_dir.exists():
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
                print(f"✓ Creado directorio de salida: {output_dir}")
            except OSError as e:
                print(f"✗ Error creando directorio de salida {output_dir}: {e}")
                raise
        
        # Crear directorio para la categoría
        category_dir = output_dir / category_name
        category_dir.mkdir(parents=True, exist_ok=True)
        
        # Nombre del archivo
        playlist_filename = f"{category_name}.m3u8"
        playlist_path = category_dir / playlist_filename
        
        # Escribir contenido del playlist
        with open(playlist_path, 'w', encoding='utf-8') as f:
            # Header M3U8
            f.write("#EXTM3U\n")
            
            # Añadir cada canción
            for song in songs:
                filepath = song.filepath
                filename = song.filename
                
                # Verificar si el archivo existe
                if os.path.exists(filepath):
                    # Crear ruta relativa
                    playlist_dir = playlist_path.parent
                    
                    # Ruta relativa desde la playlist
                    relative_path = os.path.relpath(filepath, playlist_dir)
                    
                    # Añadir entry point
                    f.write(f"#EXTINF:-1,{filename}\n")
                    f.write(f"./{relative_path}\n")
                else:
                    print(f"Archivo no encontrado: {filepath}")
        
        return str(playlist_path)
    
    def generate_all_playlists(self, classifications: List[SongClassification]) -> List[str]:
        """Genera todas las playlists posibles."""
        
        playlists_created = []
        self.last_counts = {}
        
        # Leer las categorías desde la config para no desalinear nombres
        mood_categories = self.config.get('mood_categories', [])
        for category in mood_categories:
            playlist_path = self.generate_playlist_from_classifications(
                classifications, category, min_songs=self.min_songs, max_songs=self.max_songs
            )
            if playlist_path and os.path.exists(playlist_path):
                playlists_created.append(playlist_path)
        
        # Categorías de actividad
        activity_categories = self.config.get('activity_categories', [])
        for category in activity_categories:
            playlist_path = self.generate_playlist_from_classifications(
                classifications, category, min_songs=self.min_songs, max_songs=self.max_songs
            )
            if playlist_path and os.path.exists(playlist_path):
                playlists_created.append(playlist_path)
        
        # Categorías por década
        decade_categories = self.config.get('decade_categories', [])
        for category in decade_categories:
            playlist_path = self.generate_playlist_from_classifications(
                classifications, category, min_songs=self.min_songs, max_songs=self.max_songs
            )
            if playlist_path and os.path.exists(playlist_path):
                playlists_created.append(playlist_path)
        
        # Categorías por género (combinaciones + playlists de género simple)
        genre_categories = list(self.config.get('genre_combinations', []))
        for name in (self.config.get('genre_playlists', {}) or {}).keys():
            if name not in genre_categories:
                genre_categories.append(name)
        for category in genre_categories:
            playlist_path = self.generate_playlist_from_classifications(
                classifications, category, min_songs=self.min_songs, max_songs=self.max_songs
            )
            if playlist_path and os.path.exists(playlist_path):
                playlists_created.append(playlist_path)
        
        self.last_stats = self._coverage_stats(classifications)
        return playlists_created

    def _coverage_stats(self, classifications: List[SongClassification]) -> dict:
        """Estadísticas de cobertura: canciones totales, asignadas y por playlist."""
        total = len({c.filepath or c.filename for c in classifications})
        assigned = {
            c.filepath or c.filename for c in classifications
            if (c.mood_categories or c.activity_categories
                or c.decade_categories or c.genre_combinations)
        }
        counts = self.last_counts or {}
        return {
            'total_songs': total,
            'songs_with_category': len(assigned),
            'songs_without_category': total - len(assigned),
            'coverage_percent': round(len(assigned) / total * 100, 1) if total else 0.0,
            'songs_per_playlist': dict(sorted(counts.items())),
        }
    


if __name__ == "__main__":
    generator = PlaylistGenerator()
    print("PlaylistGenerator inicializado correctamente")
    print(f"Directorio de salida: {generator.output_path}")
