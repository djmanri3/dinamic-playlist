#!/usr/bin/env python3
"""Módulo de clasificación musical por categorías."""

import yaml
from typing import Dict, List
from dataclasses import dataclass


@dataclass
class SongClassification:
    """Clase que representa la clasificación de una canción."""
    filepath: str
    filename: str
    mood_categories: List[str]
    activity_categories: List[str]
    decade_categories: List[str]
    genre_combinations: List[str]
    confidence: float
    primary_category: str


class MusicClassifier:
    """Clasificador musical basado en reglas y características de audio."""
    
    def __init__(self, config_path: str = "config/config.yaml"):
        """Inicializa el clasificador con la configuración."""
        self.config = self._load_config(config_path)
        self.classification_models = self.config.get("classification_models", {})
    
    def _load_config(self, config_path: str) -> dict:
        """Carga la configuración desde un archivo YAML."""
        with open(config_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)

    @staticmethod
    def _matches_thresholds(features: Dict, thresholds: Dict) -> bool:
        """Devuelve True solo si se cumplen TODOS los umbrales definidos.

        Antes se contaban los criterios cumplidos e ignoraban los fallidos,
        lo que hacía que una canción coincidiera con categorías opuestas.
        """
        if not thresholds:
            return False

        # El filtro de géneros (si existe) también es obligatorio
        genre_filter = thresholds.get('genres')
        if genre_filter:
            song_genre = str(features.get('genre', '') or '').lower()
            if not any(str(g).lower() in song_genre for g in genre_filter):
                return False

        for key, threshold in thresholds.items():
            if key == 'genres':
                continue
            if key.startswith('min_'):
                field = key[4:]
                value = features.get(field)
                if value is None or float(value) < float(threshold):
                    return False
            elif key.startswith('max_'):
                field = key[4:]
                value = features.get(field)
                if value is None or float(value) > float(threshold):
                    return False
        return True

    def classify_by_mood(self, features: Dict) -> List[str]:
        """Clasifica una canción por estado de ánimo."""
        mood_categories = self.classification_models.get("mood_categories", {})
        return [
            mood for mood, thresholds in mood_categories.items()
            if self._matches_thresholds(features, thresholds)
        ]
    
    def classify_by_activity(self, features: Dict) -> List[str]:
        """Clasifica una canción por actividad."""
        activity_categories = self.classification_models.get("activity_categories", {})
        return [
            activity for activity, thresholds in activity_categories.items()
            if self._matches_thresholds(features, thresholds)
        ]
    
    def classify_by_decade(self, features: Dict) -> List[str]:
        """Clasifica una canción por década."""
        decade_categories = self.classification_models.get("decade_categories", {})
        return [
            decade for decade, thresholds in decade_categories.items()
            if self._matches_thresholds(features, thresholds)
        ]
    
    def classify_by_genre(self, features: Dict) -> List[str]:
        """Clasifica una canción por género combinado."""
        genre_combinations = self.classification_models.get("genre_combinations", {})
        return [
            genre_combo for genre_combo, thresholds in genre_combinations.items()
            if self._matches_thresholds(features, thresholds)
        ]
    
    def classify_by_genre_playlists(self, features: Dict) -> List[str]:
        """Clasifica por playlists de género simple (p. ej. electronica, pop...)."""
        genre_playlists = self.config.get("genre_playlists", {}) or {}
        song_genre = str(features.get('genre', '') or '').lower().strip()
        if not song_genre:
            return []

        matched = []
        for name, cfg in genre_playlists.items():
            for genre in (cfg.get('genres', []) or []):
                genre = str(genre).lower()
                if genre in song_genre or song_genre in genre:
                    matched.append(name)
                    break
        return matched

    def classify_song(self, features: Dict) -> SongClassification:
        """Clasifica una canción en todas las categorías."""
        
        mood_categories = self.classify_by_mood(features)
        activity_categories = self.classify_by_activity(features)
        decade_categories = self.classify_by_decade(features)
        genre_combinations = list(dict.fromkeys(
            self.classify_by_genre(features) + self.classify_by_genre_playlists(features)
        ))
        
        # Calcular confianza
        total_criteria = len(mood_categories) + len(activity_categories) + len(decade_categories) + len(genre_combinations)
        confidence = min(1.0, total_criteria / 4.0)
        
        # Determinar categoría principal
        primary_category = ""
        if confidence > 0.5:
            if len(mood_categories) >= len(activity_categories) and len(mood_categories) >= len(decade_categories):
                primary_category = f"mood:{mood_categories[0]}"
            elif len(activity_categories) >= len(decade_categories):
                primary_category = f"activity:{activity_categories[0]}"
            else:
                primary_category = f"decade:{decade_categories[0]}"
        
        return SongClassification(
            filepath=features.get('filepath', ''),
            filename=features.get('filename', ''),
            mood_categories=mood_categories,
            activity_categories=activity_categories,
            decade_categories=decade_categories,
            genre_combinations=genre_combinations,
            confidence=confidence,
            primary_category=primary_category
        )
    


if __name__ == "__main__":
    classifier = MusicClassifier()
    print("MusicClassifier inicializado correctamente")
    print(f"Categorías de ánimo disponibles: {list(classifier.classification_models.get('mood_categories', {}).keys())}")
    print(f"Categorías de actividad disponibles: {list(classifier.classification_models.get('activity_categories', {}).keys())}")
    print(f"Categorías de década disponibles: {list(classifier.classification_models.get('decade_categories', {}).keys())}")
    print(f"Combinaciones de género disponibles: {list(classifier.classification_models.get('genre_combinations', {}).keys())}")
