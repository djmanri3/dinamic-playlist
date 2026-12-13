#!/usr/bin/env python3
"""Módulo de clasificación musical por categorías.

Sustituye los filtros binarios por *scores de afinidad* (0-100) por factor.
Cada categoría tiene su propio umbral, que se relaja de forma adaptativa si
una categoría se queda con pocas canciones. Una canción puede pertenecer a
varias playlists a la vez y los metadatos incompletos nunca la descartan:
los factores desconocidos simplemente no participan en la media.

Endurecimientos añadidos para evitar la sobre-asignación (una canción en
todas las categorías a la vez):

* **Factores esenciales**: los modelos pueden declarar ``essential: [campo]``.
  Ese factor pesa el triple en la media y, si queda completamente fuera de
  rango, la afinidad se topa en ``ESSENTIAL_FAIL_CAP`` (por debajo del umbral
  mínimo de relajación), de modo que la canción no puede entrar ni con
  umbrales adaptativos al mínimo.
* **Crédito parcial más estricto**: la tolerancia fuera de rango se redujo a
  ``PARTIAL_MARGIN`` veces el ancho del rango.
* **Exclusión mutua**: categorías contradictorias (p. ej. ``alegre`` y
  ``triste``) no coexisten en la misma canción; se conserva la de mayor
  afinidad.
"""

import yaml
from typing import Dict, List, Optional
from dataclasses import dataclass, field


# Tolerancia fuera del rango de un factor, en fracciones del ancho del rango,
# dentro de la cual el crédito parcial cae linealmente hasta 0. Reducida de
# 0.5 a 0.25: antes, un factor muy fuera de rango aún sumaba casi la mitad
# de su puntuación y diluía en la media los factores que sí definían la
# categoría.
PARTIAL_MARGIN = 0.25

# Peso del factor de género: por encima del resto para que discrimine tema.
GENRE_WEIGHT = 2.0

# Peso de un factor declarado esencial en el modelo (``essential: [campo]``):
# domina la media frente al resto de factores (peso 1.0).
ESSENTIAL_WEIGHT = 3.0

# Tope de afinidad cuando un factor esencial queda completamente fuera de
# rango (crédito parcial agotado). Por debajo de ``MIN_THRESHOLD`` para que
# la relajación adaptativa no pueda rescatar a una canción que no cumple su
# factor definitorio, por muy bien que encaje el resto.
ESSENTIAL_FAIL_CAP = 34.0

# Pares contradictorios dentro de una misma familia: una canción no puede
# ser, a la vez, "alegre" y "triste" o "fiesta" y "descanso". Si ambas
# superan su umbral, se conserva la de mayor afinidad.
CONFLICTING_PAIRS = {
    'mood': (
        ('alegre', 'triste'),
        ('energetico', 'relajante'),
    ),
    'activity': (
        ('fiesta', 'descanso'),
        ('fiesta', 'trabajo'),
        ('fiesta', 'concentracion'),
        ('trabajo', 'descanso'),
    ),
}

# Umbral base de pertenencia y límites de la relajación adaptativa.
DEFAULT_THRESHOLD = 50.0
MIN_THRESHOLD = 35.0
THRESHOLD_STEP = 5.0

# Afinidad máxima de una canción cuyo género conocido NO encaja con el modelo.
# Queda por debajo de MIN_THRESHOLD para no romper la coherencia temática.
GENRE_MISMATCH_CAP = 30.0

# Afinidad máxima si el año conocido cae fuera del rango del modelo (nostalgia).
# Por debajo del umbral mínimo de expansión para no colar canciones nuevas.
YEAR_MISMATCH_CAP = 25.0

# Orden de prioridad para elegir la categoría principal de una canción.
CATEGORY_PRIORITY = ("mood", "activity", "genre", "decade")

SCORED_KINDS = ("mood", "activity", "genre")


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
    affinity_scores: Dict[str, float] = field(default_factory=dict)


class MusicClassifier:
    """Clasificador musical basado en afinidad y características de audio."""

    def __init__(self, config_path: str = "config/config.yaml"):
        """Inicializa el clasificador con la configuración."""
        self.config = self._load_config(config_path)
        self.classification_models = self.config.get("classification_models", {}) or {}

    def _load_config(self, config_path: str) -> dict:
        """Carga la configuración desde un archivo YAML."""
        with open(config_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f) or {}

    # ------------------------------------------------------------------ #
    # Factores individuales                                              #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _score_range(value, lo=None, hi=None,
                     margin: float = PARTIAL_MARGIN) -> Optional[float]:
        """Devuelve 0-100 según lo cerca que esté ``value`` del rango [lo, hi].

        Dentro del rango: 100. Fuera: crédito decreciente y monótono hasta 0,
        agotada la tolerancia (``margin`` veces el ancho del rango). Si falta
        el valor o no hay ningún límite, el factor se desactiva (``None``).
        """
        if value is None or (lo is None and hi is None):
            return None
        try:
            value = float(value)
            lo = None if lo is None else float(lo)
            hi = None if hi is None else float(hi)
        except (TypeError, ValueError):
            return None

        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo

        if lo is not None and hi is not None:
            if lo <= value <= hi:
                return 100.0
            width = max(hi - lo, 1e-6)
            distance = lo - value if value < lo else value - hi
        elif lo is not None:
            if value >= lo:
                return 100.0
            width = max(abs(lo), 1e-6)
            distance = lo - value
        else:
            if value <= hi:
                return 100.0
            width = max(abs(hi), 1e-6)
            distance = value - hi

        tolerance = margin * width
        if tolerance <= 0:
            return 0.0
        score = 100.0 * (1.0 - distance / tolerance)
        return round(max(0.0, min(100.0, score)), 2)

    @staticmethod
    def _normalize_genre(text) -> str:
        """Normaliza un género para compararlo (minúsculas, sin separadores)."""
        text = str(text or "").lower()
        for char in '[]"\'&/_-|,;':
            text = text.replace(char, ' ')
        return ' '.join(text.split())

    @classmethod
    def _genre_matches(cls, song_genre, model_genres) -> Optional[bool]:
        """Compara el género de la canción con los géneros del modelo.

        Devuelve ``None`` si no hay datos suficientes (no penaliza) y
        ``True``/``False`` si se puede decidir.
        """
        if not model_genres:
            return None
        song = cls._normalize_genre(song_genre)
        if not song:
            return None

        song_tokens = set(song.split())
        for genre in model_genres:
            target = cls._normalize_genre(genre)
            if not target:
                continue
            if target in song or song in target:
                return True
            target_tokens = set(target.split())
            if target_tokens and target_tokens.issubset(song_tokens):
                return True
        return False

    @staticmethod
    def _feature_value(features: Dict, field_name: str):
        """Lee un campo de features, aceptando ``bpm``/``tempo`` como alias."""
        value = features.get(field_name)
        if value is None and field_name == 'tempo':
            value = features.get('bpm')
        if value is None and field_name == 'bpm':
            value = features.get('tempo')
        return value

    def _score_models(self, features: Dict, model: Dict) -> Optional[float]:
        """Calcula la afinidad (0-100) de una canción con un modelo."""
        model = model or {}
        genres = model.get('genres') or []
        if isinstance(genres, str):
            genres = [genres]

        # La nostalgia se define por el año: sin año no se puede inferir.
        if model.get('require_year') and features.get('year') is None:
            return None

        genre_score = None
        genre_known = False
        if genres:
            matched = self._genre_matches(
                f"{features.get('genre') or ''} {features.get('genres') or ''}".strip(),
                genres,
            )
            if matched is not None:
                genre_known = True
                genre_score = 100.0 if matched else 0.0

        # Agrupa min_/max_ por campo para no duplicar factores del mismo campo.
        bounds = {}
        for key, threshold in model.items():
            if key.startswith('min_'):
                bounds.setdefault(key[4:], {})['lo'] = threshold
            elif key.startswith('max_'):
                bounds.setdefault(key[4:], {})['hi'] = threshold

        # Factores que definen la categoría: pesan el triple y, si quedan
        # completamente fuera de rango, descartan la asignación más abajo.
        essential = {str(name) for name in (model.get('essential') or [])}
        essential_failed = False

        scores = []
        weights = []
        if genre_score is not None:
            scores.append(genre_score)
            weights.append(float(model.get('weight', GENRE_WEIGHT)))

        for name, limit in bounds.items():
            score = self._score_range(
                self._feature_value(features, name),
                limit.get('lo'), limit.get('hi'),
            )
            if score is None:
                continue
            is_essential = name in essential
            scores.append(score)
            weights.append(ESSENTIAL_WEIGHT if is_essential else 1.0)
            # Valor ausente (``score is None``) no falla: desconocido no es
            # incompatible, simplemente no aporta evidencia.
            if is_essential and score <= 0.0:
                essential_failed = True

        if not scores:
            # Sin ningún factor disponible no hay evidencia para puntuar.
            return None

        total = sum(s * w for s, w in zip(scores, weights)) / sum(weights)

        # Un factor esencial fuera de rango descalifica la categoría aunque
        # el resto encaje: es el factor que la define.
        if essential_failed:
            total = min(total, ESSENTIAL_FAIL_CAP)

        # Las playlists de género solo admiten canciones cuyo género encaje
        # (conocido y coincidente); el resto de familias no se ven afectadas.
        if genres and not genre_known:
            total = min(total, GENRE_MISMATCH_CAP)
        elif genre_known and genre_score == 0.0:
            total = min(total, GENRE_MISMATCH_CAP)

        # La nostalgia se define por el año: fuera del rango pierde fuerza.
        year = features.get('year')
        if year is not None and ('min_year' in model or 'max_year' in model):
            if not self._check_decade(year, model):
                total = min(total, YEAR_MISMATCH_CAP)

        return round(max(0.0, min(100.0, total)), 2)

    # ------------------------------------------------------------------ #
    # Puntuación global                                                  #
    # ------------------------------------------------------------------ #
    def _models_for_kind(self, kind: str) -> Dict[str, Dict]:
        """Devuelve los modelos de una familia (mood, activity, decade, genre)."""
        models = self.classification_models
        if kind == 'mood':
            return models.get('mood_categories', {}) or {}
        if kind == 'activity':
            return models.get('activity_categories', {}) or {}
        if kind == 'decade':
            return models.get('decade_categories', {}) or {}
        if kind == 'genre':
            merged = dict(models.get('genre_combinations', {}) or {})
            for name, cfg in (self.config.get('genre_playlists', {}) or {}).items():
                if name in merged:
                    continue
                genres = cfg.get('genres', []) if isinstance(cfg, dict) else cfg
                merged[name] = {
                    'genres': list(genres or []),
                    'threshold': cfg.get('threshold', DEFAULT_THRESHOLD)
                    if isinstance(cfg, dict) else DEFAULT_THRESHOLD,
                    'expand_thresholds': False,
                }
            return merged
        return {}

    def _scores_for(self, features: Dict) -> Dict[str, Dict[str, Optional[float]]]:
        """Calcula las afinidades de una canción con todos los modelos."""
        return {
            kind: {
                name: self._score_models(features, model)
                for name, model in self._models_for_kind(kind).items()
            }
            for kind in ('mood', 'activity', 'decade', 'genre')
        }

    @staticmethod
    def _base_thresholds(models_by_kind: Dict[str, Dict]) -> Dict[str, Dict[str, float]]:
        """Umbrales sin relajación, tomados de cada modelo o del valor base."""
        return {
            kind: {
                name: float((model or {}).get('threshold', DEFAULT_THRESHOLD))
                for name, model in models.items()
            }
            for kind, models in models_by_kind.items()
        }

    def _resolve_thresholds(self, raw_scores: List[Dict], min_songs: int) -> Dict:
        """Relaja por categoría el umbral mientras no se alcance ``min_songs``.

        La relajación es independiente por categoría, así una playlist con poca
        cobertura amplía criterios sin relajar las demás.
        """
        min_songs = max(1, int(min_songs or 1))
        thresholds = {}
        for kind in SCORED_KINDS:
            models = self._models_for_kind(kind)
            thresholds[kind] = {}
            for name, model in models.items():
                model = model or {}
                base = float(model.get('threshold', DEFAULT_THRESHOLD))
                expand = bool(model.get('expand_thresholds',
                                        kind in ('mood', 'activity')))
                if not expand:
                    thresholds[kind][name] = base
                    continue

                values = [
                    row.get(kind, {}).get(name)
                    for row in raw_scores
                    if row.get(kind, {}).get(name) is not None
                ]
                threshold = base
                while threshold > MIN_THRESHOLD:
                    if sum(1 for value in values if value >= threshold) >= min_songs:
                        break
                    threshold = max(MIN_THRESHOLD, threshold - THRESHOLD_STEP)
                thresholds[kind][name] = threshold
        return thresholds

    # ------------------------------------------------------------------ #
    # Construcción de la clasificación                                   #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _check_decade(year, model: Dict) -> bool:
        """Pertenencia exacta a una década (sin tolerancia)."""
        if year is None:
            return False
        try:
            year = int(year)
        except (TypeError, ValueError):
            return False

        lo = model.get('min_year')
        hi = model.get('max_year')
        if lo is None and hi is None:
            return False
        if lo is not None and year < int(lo):
            return False
        if hi is not None and year > int(hi):
            return False
        return True

    @staticmethod
    def _select(scores: Dict[str, Optional[float]],
                thresholds: Dict[str, float]) -> List[str]:
        """Nombres de categoría cuya afinidad supera su umbral."""
        return [
            name for name, score in scores.items()
            if score is not None and score >= thresholds.get(name, DEFAULT_THRESHOLD)
        ]

    @staticmethod
    def _resolve_conflicts(names: List[str], scores: Dict[str, Optional[float]],
                           kind: str) -> List[str]:
        """Elimina categorías contradictorias conservando la más afin.

        De cada par de ``CONFLICTING_PAIRS`` presente a la vez en ``names``
        se descarta el de menor afinidad (empate: orden alfabético, para que
        el resultado sea determinista). El orden del resto se conserva.
        """
        selected = list(names)
        for first, second in CONFLICTING_PAIRS.get(kind, ()):
            if first in selected and second in selected:
                loser = min(
                    (first, second),
                    key=lambda name: (float(scores.get(name) or 0.0), name),
                )
                selected.remove(loser)
        return selected

    def _build_classification(self, features: Dict, raw: Dict,
                              thresholds: Dict) -> SongClassification:
        """Compone la clasificación de una canción a partir de sus afinidades."""
        mood_scores = raw.get('mood', {})
        activity_scores = raw.get('activity', {})
        mood = self._resolve_conflicts(
            self._select(mood_scores, thresholds.get('mood', {})),
            mood_scores, 'mood',
        )
        activity = self._resolve_conflicts(
            self._select(activity_scores, thresholds.get('activity', {})),
            activity_scores, 'activity',
        )
        genre = self._select(raw.get('genre', {}), thresholds.get('genre', {}))

        decades = [
            name for name, model in self._models_for_kind('decade').items()
            if self._check_decade(features.get('year'), model or {})
        ]

        affinity = {
            f'{kind}:{name}': float(score)
            for kind in ('mood', 'activity', 'decade', 'genre')
            for name, score in raw.get(kind, {}).items()
            if score is not None
        }

        by_kind = {
            'mood': mood,
            'activity': activity,
            'genre': genre,
            'decade': decades,
        }
        assigned_scores = [
            raw.get(kind, {}).get(name) or 0.0
            for kind, names in by_kind.items() for name in names
        ]
        confidence = round(max(assigned_scores) / 100.0, 3) if assigned_scores else 0.0

        primary = ""
        for kind in CATEGORY_PRIORITY:
            names = by_kind[kind]
            if names:
                best = max(names, key=lambda name: raw.get(kind, {}).get(name) or 0.0)
                primary = f'{kind}:{best}'
                break

        return SongClassification(
            filepath=features.get('filepath', ''),
            filename=features.get('filename', ''),
            mood_categories=mood,
            activity_categories=activity,
            decade_categories=decades,
            genre_combinations=genre,
            confidence=confidence,
            primary_category=primary,
            affinity_scores=affinity,
        )

    # ------------------------------------------------------------------ #
    # API pública                                                        #
    # ------------------------------------------------------------------ #
    def classify_song(self, features: Dict) -> SongClassification:
        """Clasifica una canción individual con los umbrales base."""
        raw = self._scores_for(features)
        models_by_kind = {kind: self._models_for_kind(kind) for kind in SCORED_KINDS}
        thresholds = self._base_thresholds(models_by_kind)
        return self._build_classification(features, raw, thresholds)

    def classify_songs(self, features_list: List[Dict],
                       min_songs: Optional[int] = None) -> List[SongClassification]:
        """Clasifica un lote aplicando umbrales adaptativos por categoría.

        Con el corpus completo se puede detectar qué categorías se quedan por
        debajo de ``min_songs`` y relajar solo esas.
        """
        if min_songs is None:
            min_songs = self.config.get('min_songs_per_playlist', 3)
        raw_all = [self._scores_for(features) for features in features_list]
        thresholds = self._resolve_thresholds(raw_all, min_songs)
        return [
            self._build_classification(features, raw, thresholds)
            for features, raw in zip(features_list, raw_all)
        ]

    # Compatibilidad con la API anterior de clasificación por familia.
    def classify_by_mood(self, features: Dict) -> List[str]:
        """Clasifica una canción por estado de ánimo."""
        return self.classify_song(features).mood_categories

    def classify_by_activity(self, features: Dict) -> List[str]:
        """Clasifica una canción por actividad."""
        return self.classify_song(features).activity_categories

    def classify_by_decade(self, features: Dict) -> List[str]:
        """Clasifica una canción por década (límites exactos)."""
        return self.classify_song(features).decade_categories

    def classify_by_genre(self, features: Dict) -> List[str]:
        """Clasifica una canción por género combinado."""
        raw = self._scores_for(features).get('genre', {})
        models = self.classification_models.get('genre_combinations', {}) or {}
        return [
            name for name, model in models.items()
            if raw.get(name) is not None
            and raw[name] >= float((model or {}).get('threshold', DEFAULT_THRESHOLD))
        ]

    def classify_by_genre_playlists(self, features: Dict) -> List[str]:
        """Clasifica por playlists de género simple (p. ej. electronica, pop...)."""
        raw = self._scores_for(features).get('genre', {})
        genre_playlists = self.config.get('genre_playlists', {}) or {}
        return [
            name for name in genre_playlists
            if raw.get(name) is not None and raw[name] >= DEFAULT_THRESHOLD
        ]

    @classmethod
    def _matches_thresholds(cls, features: Dict, thresholds: Dict) -> bool:
        """Compatibilidad: True si todos los umbrales del modelo se cumplen."""
        if not thresholds:
            return False
        for key, threshold in thresholds.items():
            if key in ('genres', 'expand_thresholds', 'threshold', 'weight'):
                continue
            if key.startswith('min_') or key.startswith('max_'):
                field_name = key[4:]
                value = cls._feature_value(features, field_name)
                if value is None:
                    return False
                value = float(value)
                if key.startswith('min_') and value < float(threshold):
                    return False
                if key.startswith('max_') and value > float(threshold):
                    return False
        genre_filter = thresholds.get('genres')
        if genre_filter:
            matched = cls._genre_matches(features.get('genre'), genre_filter)
            if matched is False:
                return False
        return True


if __name__ == "__main__":
    classifier = MusicClassifier()
    print("MusicClassifier inicializado correctamente")
    print(f"Categorías de ánimo disponibles: {list(classifier.classification_models.get('mood_categories', {}).keys())}")
    print(f"Categorías de actividad disponibles: {list(classifier.classification_models.get('activity_categories', {}).keys())}")
    print(f"Categorías de década disponibles: {list(classifier.classification_models.get('decade_categories', {}).keys())}")
    print(f"Combinaciones de género disponibles: {list(classifier.classification_models.get('genre_combinations', {}).keys())}")
    print(f"Playlists de género disponibles: {list((classifier.config.get('genre_playlists', {}) or {}).keys())}")
