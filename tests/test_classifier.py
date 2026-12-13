#!/usr/bin/env python3
"""Pruebas del clasificador por afinidad y del generador de playlists.

Cubre los requisitos: categorías y nombres conservados, décadas exactas,
afinidades 0-100, pertenencia múltiple, umbrales adaptativos, ausencia de
límites máximos/duplicados y estadísticas de cobertura.
"""

import os
import sys
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from classifier import MusicClassifier
from playlist_generator import PlaylistGenerator

CONFIG_PATH = os.path.join(BASE_DIR, "config", "config.yaml")

MOOD = ["alegre", "triste", "melancolico", "nostalgico",
        "romantico", "relajante", "energetico"]
ACTIVITY = ["entrenamiento", "conduccion", "concentracion",
            "trabajo", "descanso", "fiesta"]
DECADES = ["1980s", "1990s", "2000s", "2010s", "2020s"]
COMBOS = ["electronica_relajante", "rock_energico",
          "pop_nostalgico", "hip_hop_entrenamiento"]
GENRE_PLAYLISTS = ["electronica", "pop", "rock", "hip_hop", "rnb_soul", "latin"]


def features(genre="pop", year=2023, energy=0.8, valence=0.6, tempo=120.0,
             danceability=0.7, acousticness=0.2, instrumentalness=0.1,
             liveness=0.1, filepath="track.mp3", filename=None):
    """Features sintéticas con valores por defecto de una canción pop actual."""
    return {
        "filepath": filepath,
        "filename": filename or os.path.basename(filepath),
        "genre": genre,
        "year": year,
        "energy": energy,
        "valence": valence,
        "tempo": tempo,
        "bpm": tempo,
        "danceability": danceability,
        "acousticness": acousticness,
        "instrumentalness": instrumentalness,
        "liveness": liveness,
    }


class ClassifierTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.classifier = MusicClassifier(CONFIG_PATH)

    def test_categories_and_names_are_preserved(self):
        models = self.classifier.classification_models
        self.assertEqual(list(models["mood_categories"]), MOOD)
        self.assertEqual(list(models["activity_categories"]), ACTIVITY)
        self.assertEqual(list(models["decade_categories"]), DECADES)
        self.assertEqual(list(models["genre_combinations"]), COMBOS)
        self.assertEqual(list(self.classifier.config["genre_playlists"]), GENRE_PLAYLISTS)

    def test_decade_membership_is_exact(self):
        cases = {1980: "1980s", 1989: "1980s", 1990: "1990s",
                 1995: "1990s", 2005: "2000s", 2015: "2010s",
                 2023: "2020s", 2026: "2020s"}
        for year, decade in cases.items():
            result = self.classifier.classify_song(features(year=year))
            self.assertEqual(result.decade_categories, [decade], year)

        self.assertEqual(
            self.classifier.classify_song(features(year=None)).decade_categories, []
        )

    def test_score_range_semantics(self):
        score = self.classifier._score_range
        self.assertEqual(score(0.7, 0.5, 0.9), 100.0)
        self.assertIsNone(score(None, 0.5, 0.9))
        self.assertIsNone(score(0.7, None, None))

        outside = score(0.2, 0.5, None)
        further = score(0.0, 0.5, None)
        self.assertGreaterEqual(outside, further)
        self.assertLessEqual(outside, 100.0)
        self.assertGreaterEqual(further, 0.0)

        # Al agotar la tolerancia el crédito es 0 y nunca supera 100.
        self.assertEqual(score(-10.0, 0.4, 0.6), 0.0)
        self.assertLessEqual(score(1000.0, 0.0, 1.0), 100.0)

    def test_affinity_scores_are_bounded(self):
        result = self.classifier.classify_song(features())
        self.assertTrue(result.affinity_scores)
        for name, score in result.affinity_scores.items():
            self.assertGreaterEqual(score, 0.0, name)
            self.assertLessEqual(score, 100.0, name)

    def test_song_belongs_to_multiple_playlists(self):
        result = self.classifier.classify_song(features())
        total = (len(result.mood_categories) + len(result.activity_categories)
                 + len(result.decade_categories) + len(result.genre_combinations))
        self.assertGreaterEqual(total, 4)
        self.assertIn("alegre", result.mood_categories)
        self.assertIn("energetico", result.mood_categories)
        self.assertIn("pop", result.genre_combinations)
        self.assertEqual(result.decade_categories, ["2020s"])

    def test_primary_category_prioritizes_mood_over_decade(self):
        result = self.classifier.classify_song(features())
        self.assertTrue(result.primary_category.startswith("mood:"))

    def test_genre_discrimination(self):
        pop = self.classifier.classify_song(features(genre="pop"))
        self.assertIn("pop", pop.genre_combinations)
        self.assertNotIn("rock_energico", pop.genre_combinations)
        self.assertNotIn("hip_hop_entrenamiento", pop.genre_combinations)

        rock = self.classifier.classify_song(features(genre="rock"))
        self.assertIn("rock_energico", rock.genre_combinations)
        self.assertNotIn("pop_nostalgico", rock.genre_combinations)

    def test_missing_metadata_does_not_exclude(self):
        # Sin género ni año: sigue clasificándose por sus rasgos acústicos.
        result = self.classifier.classify_song(features(genre=None, year=None))
        self.assertTrue(result.mood_categories or result.activity_categories)
        self.assertEqual(result.decade_categories, [])
        self.assertEqual(result.genre_combinations, [])
        self.assertNotIn("nostalgico", result.mood_categories)

        # Sin ningún metadato: devuelve una clasificación válida, no un error.
        empty = self.classifier.classify_song(
            {"filepath": "empty.mp3", "filename": "empty.mp3"}
        )
        self.assertEqual(empty.filepath, "empty.mp3")
        self.assertEqual(empty.decade_categories, [])

    def test_sadness_vs_happiness_and_romanticism(self):
        happy = self.classifier.classify_song(features())
        self.assertNotIn("triste", happy.mood_categories)
        self.assertNotIn("melancolico", happy.mood_categories)

        sad = self.classifier.classify_song(features(
            genre="folk", year=2000, energy=0.2, valence=0.15,
            tempo=70, danceability=0.3, acousticness=0.85,
            instrumentalness=0.5,
        ))
        self.assertIn("triste", sad.mood_categories)
        self.assertNotIn("alegre", sad.mood_categories)
        self.assertNotIn("energetico", sad.mood_categories)

    def test_nostalgia_requires_old_year(self):
        old = self.classifier.classify_song(features(year=1995))
        self.assertIn("nostalgico", old.mood_categories)

        new = self.classifier.classify_song(features(year=2023))
        self.assertNotIn("nostalgico", new.mood_categories)

        unknown = self.classifier.classify_song(features(year=None))
        self.assertNotIn("nostalgico", unknown.mood_categories)
        self.assertNotIn("pop_nostalgico", unknown.genre_combinations)

    def test_nostalgia_expansion_does_not_admit_new_songs(self):
        old = [features(filepath=f"old{i}.mp3", year=1995) for i in range(2)]
        new = features(filepath="new.mp3", year=2023)
        results = self.classifier.classify_songs(old + [new], min_songs=3)

        self.assertTrue(all("nostalgico" in item.mood_categories
                            for item in results[:2]))
        self.assertNotIn("nostalgico", results[-1].mood_categories)
        self.assertNotIn("pop_nostalgico", results[-1].genre_combinations)

    def test_adaptive_thresholds_expand_small_categories(self):
        raw = [
            {"mood": {"alegre": 45.0}, "activity": {}, "decade": {}, "genre": {}},
            {"mood": {"alegre": 46.0}, "activity": {}, "decade": {}, "genre": {}},
            {"mood": {"alegre": 44.0}, "activity": {}, "decade": {}, "genre": {}},
        ]
        thresholds = self.classifier._resolve_thresholds(raw, min_songs=3)
        self.assertLess(thresholds["mood"]["alegre"], 50.0)
        self.assertGreaterEqual(thresholds["mood"]["alegre"], 35.0)
        # Los géneros simples no se relajan: exigen coincidencia de género.
        self.assertEqual(thresholds["genre"]["pop"], 50.0)

    def test_failed_analysis_produces_empty_classification(self):
        # Canción cuyo audio falló: las features llegan a ``None`` y el
        # clasificador las ignora en vez de clasificar con datos falsos.
        failed = {
            "filepath": "broken.mp3", "filename": "broken.mp3",
            "year": None, "genre": None,
            "analysis_error": "no se pudo decodificar",
            "energy": None, "valence": None, "tempo": None, "bpm": None,
            "danceability": None, "acousticness": None,
            "instrumentalness": None, "liveness": None,
        }
        self.assertIsNone(
            self.classifier._score_models(failed, {"min_energy": 0.5})
        )

        result = self.classifier.classify_song(failed)
        self.assertEqual(result.mood_categories, [])
        self.assertEqual(result.activity_categories, [])
        self.assertEqual(result.genre_combinations, [])
        self.assertEqual(result.decade_categories, [])
        self.assertEqual(result.confidence, 0.0)

        # Los metadatos supervivientes sí se aprovechan: el año basta para
        # asignar la década exacta aunque el audio sea irrecuperable.
        with_year = self.classifier.classify_song({**failed, "year": 2005})
        self.assertEqual(with_year.decade_categories, ["2000s"])

    def test_batch_classification_uses_relaxed_threshold(self):
        classifier = MusicClassifier(CONFIG_PATH)

        def scores_for(_features):
            return {
                "mood": {"alegre": 45.0},
                "activity": {},
                "decade": {},
                "genre": {},
            }

        classifier._scores_for = scores_for
        songs = [features(filepath=f"s{i}.mp3") for i in range(3)]

        single = classifier.classify_song(songs[0])
        self.assertNotIn("alegre", single.mood_categories)

        batch = classifier.classify_songs(songs, min_songs=3)
        self.assertTrue(all("alegre" in item.mood_categories for item in batch))

    def test_essential_factor_caps_affinity(self):
        sad_model = self.classifier.classification_models["mood_categories"]["triste"]
        self.assertIn("valence", sad_model.get("essential", []))

        # Todo encaja con ``triste`` (energía baja, acústica) salvo el
        # factor esencial: el valence alto agota su crédito parcial.
        mismatch = self.classifier._score_models(
            features(valence=0.9, energy=0.1, acousticness=0.9), sad_model)
        self.assertIsNotNone(mismatch)
        # El tope queda por debajo de ``MIN_THRESHOLD`` (35): la canción
        # no puede entrar ni con el umbral más relajado.
        self.assertLess(mismatch, 35.0)

        # Con el factor esencial dentro de rango la afinidad no se topa.
        matching = self.classifier._score_models(
            features(valence=0.2, energy=0.1, acousticness=0.9), sad_model)
        self.assertGreater(matching, mismatch)

    def test_essential_fail_is_not_rescued_by_relaxation(self):
        # Tres canciones con valence alto y resto "triste": aunque la
        # relajación adaptativa baje el umbral al mínimo, el factor
        # esencial las excluye de todas formas.
        songs = [
            features(filepath=f"s{i}.mp3", valence=0.9, energy=0.1,
                     acousticness=0.9)
            for i in range(3)
        ]
        results = self.classifier.classify_songs(songs, min_songs=3)
        for result in results:
            self.assertNotIn("triste", result.mood_categories)
            self.assertLess(result.affinity_scores["mood:triste"], 35.0)

    def test_conflicting_categories_resolve_to_best(self):
        resolve = self.classifier._resolve_conflicts
        # Mood: alegre gana a triste por afinidad.
        self.assertEqual(
            resolve(["alegre", "triste"],
                    {"alegre": 70.0, "triste": 65.0}, "mood"),
            ["alegre"],
        )
        # Actividad: descanso gana a fiesta y a trabajo.
        self.assertEqual(
            resolve(["fiesta", "descanso", "trabajo"],
                    {"fiesta": 55.0, "descanso": 80.0, "trabajo": 52.0},
                    "activity"),
            ["descanso"],
        )
        # Empate: determinista (el alfabéticamente primero se descarta).
        self.assertEqual(
            resolve(["alegre", "triste"],
                    {"alegre": 50.0, "triste": 50.0}, "mood"),
            ["triste"],
        )
        # Categorías que no se contradictan se conservan ambas.
        self.assertEqual(
            resolve(["alegre", "romantico"],
                    {"alegre": 70.0, "romantico": 60.0}, "mood"),
            ["alegre", "romantico"],
        )

    def test_mutual_exclusion_in_classification(self):
        classifier = MusicClassifier(CONFIG_PATH)

        def scores_for(_features):
            return {
                "mood": {"alegre": 70.0, "triste": 65.0,
                         "relajante": 60.0, "energetico": 90.0},
                "activity": {"fiesta": 55.0, "descanso": 80.0,
                             "trabajo": 52.0},
                "decade": {},
                "genre": {},
            }

        classifier._scores_for = scores_for
        result = classifier.classify_song(features())
        # triste cede ante alegre; relajante cede ante energetico.
        self.assertEqual(result.mood_categories, ["alegre", "energetico"])
        # fiesta cede ante descanso; trabajo cede ante descanso.
        self.assertEqual(result.activity_categories, ["descanso"])


class GeneratorTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.classifier = MusicClassifier(CONFIG_PATH)
        self.generator = PlaylistGenerator(CONFIG_PATH)
        self.generator.output_path = os.path.join(self.tmp.name, "playlists")
        self.generator.min_songs = 3
        self.generator.max_songs = None

    def _make_songs(self, count, **overrides):
        classifications = []
        for index in range(count):
            path = os.path.join(self.tmp.name, f"song_{index}.mp3")
            with open(path, "wb"):
                pass
            classifications.append(self.classifier.classify_song(
                features(filepath=path, **overrides)
            ))
        return classifications

    @staticmethod
    def _read_entries(path):
        with open(path, "r", encoding="utf-8") as handle:
            return [line.strip() for line in handle
                    if line.strip() and not line.startswith("#")]

    def test_no_max_limit_and_no_duplicates(self):
        classifications = self._make_songs(25)
        path = self.generator.generate_playlist_from_classifications(
            classifications + classifications, "alegre",
            min_songs=3, max_songs=None,
        )
        entries = self._read_entries(path)
        self.assertEqual(len(entries), 25)
        self.assertEqual(len(set(entries)), 25)

    def test_generate_all_playlists_and_coverage(self):
        classifications = self._make_songs(5)
        paths = self.generator.generate_all_playlists(classifications)
        self.assertTrue(paths)

        stats = self.generator.last_stats
        self.assertEqual(stats["total_songs"], 5)
        self.assertEqual(stats["songs_with_category"], 5)
        self.assertEqual(stats["songs_without_category"], 0)
        self.assertGreater(stats["coverage_percent"], 0)
        self.assertIn("songs_per_playlist", stats)
        self.assertIn("alegre", stats["songs_per_playlist"])

    def test_min_songs_is_enforced(self):
        classifications = self._make_songs(2)
        path = self.generator.generate_playlist_from_classifications(
            classifications, "alegre", min_songs=3, max_songs=None,
        )
        self.assertIsNone(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
