#!/usr/bin/env python3
"""Pruebas del analizador de audio (``music_analyzer.AudioAnalyzer``).

Cubre la detección tonal (Krumhansl-Schmuckler), la extracción de features
sobre audio sintético, el marcado de errores en vez de valores neutros y la
invalidación de la caché por versión de análisis.
"""

import os
import sqlite3
import sys
import tempfile
import unittest

import numpy as np
import yaml

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from music_analyzer import AudioAnalyzer

FEATURE_KEYS_01 = (
    "energy", "danceability", "valence", "acousticness",
    "instrumentalness", "liveness", "key_confidence", "onset_rate",
)


class KeyDetectionTests(unittest.TestCase):
    """Detección de tonalidad y modo con perfiles tonales."""

    def test_major_profile_detected(self):
        chroma = np.array(AudioAnalyzer.KEY_PROFILES[0], dtype=float)
        tonality, mode, confidence = AudioAnalyzer._estimate_key(chroma)
        self.assertEqual((tonality, mode), (0, 1))
        self.assertGreater(confidence, 0.9)

    def test_minor_profile_detected(self):
        # La menor de La: perfil menor rotado 9 semitonos (A).
        chroma = np.roll(np.array(AudioAnalyzer.KEY_PROFILES[1], dtype=float), 9)
        tonality, mode, confidence = AudioAnalyzer._estimate_key(chroma)
        self.assertEqual((tonality, mode), (9, 0))
        self.assertGreater(confidence, 0.9)

    def test_flat_chroma_has_no_key(self):
        # Silencio / cromagrama plano: sin tonalidad fiable.
        tonality, mode, confidence = AudioAnalyzer._estimate_key(np.zeros(12))
        self.assertEqual(confidence, 0.0)


class SyntheticAudioTests(unittest.TestCase):
    """Extracción completa sobre audio sintético generado en memoria."""

    @staticmethod
    def _make_beeps(path, sr=22050, seconds=3.0, bpm=120.0):
        """Ruido de fondo + pulsos periódicos (onsets a ``bpm``)."""
        rng = np.random.default_rng(42)
        y = 0.05 * rng.standard_normal(int(sr * seconds))
        beat_samples = int(60.0 / bpm * sr)
        burst = 0.4 * rng.standard_normal(int(0.02 * sr))
        burst *= np.linspace(1.0, 0.0, burst.size)
        for start in range(0, y.size - burst.size, beat_samples):
            y[start:start + burst.size] += burst
        import soundfile as sf
        sf.write(path, y, sr)

    @staticmethod
    def _make_tonal(path, freqs, sr=22050, seconds=3.0):
        """Tríada pura (sumas de senos) con pulso de amplitud a 120 bpm."""
        t = np.arange(int(sr * seconds)) / sr
        y = np.zeros_like(t)
        for f in freqs:
            y += np.sin(2 * np.pi * f * t)
        # Pulso rítmico a 2 Hz (120 bpm) para dar tempo detectable.
        y *= 0.6 + 0.4 * np.sin(2 * np.pi * 2.0 * t)
        y = 0.9 * y / np.max(np.abs(y))
        import soundfile as sf
        sf.write(path, y, sr)

    def test_valence_follows_tonal_mode(self):
        # Tríada mayor (La) frente a su homóloga menor (la): el modo tonal
        # dominante debe separar claramente el valence aunque el resto de
        # señales (tempo, densidad, timbre) sean prácticamente idénticas.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        analyzer = AudioAnalyzer.__new__(AudioAnalyzer)
        analyzer.config = {}

        def analyze(freqs, name):
            path = os.path.join(tmp.name, name)
            self._make_tonal(path, freqs)
            return analyzer._extract_audio_features(path)

        major = analyze([440.00, 554.37, 659.25], "major.wav")  # La mayor
        minor = analyze([440.00, 523.25, 659.25], "minor.wav")  # la menor

        self.assertEqual(major["mode"], 1)
        self.assertEqual(minor["mode"], 0)
        self.assertGreaterEqual(major["key_confidence"], 0.35)
        self.assertGreaterEqual(minor["key_confidence"], 0.35)

        # Sin suelo estructural: la menor fiable se ancla abajo y la mayor
        # sube; la separación debe dominar sobre brillo y tempo.
        self.assertLess(minor["valence"], 0.45)
        self.assertGreater(major["valence"] - minor["valence"], 0.3)

    def test_features_have_valid_ranges(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "beeps.wav")
        self._make_beeps(path, bpm=120.0)

        analyzer = AudioAnalyzer.__new__(AudioAnalyzer)  # sin BD ni config
        analyzer.config = {}
        features = analyzer._extract_audio_features(path)

        self.assertIsNone(features.get("analysis_error"))
        self.assertTrue(20.0 <= features["bpm"] <= 300.0)
        self.assertIsInstance(features["tonality"], int)
        self.assertTrue(0 <= features["tonality"] <= 11)
        self.assertIn(features["mode"], (0, 1))
        for key in FEATURE_KEYS_01:
            value = features[key]
            self.assertIsInstance(value, float, key)
            self.assertGreaterEqual(value, 0.0, key)
            self.assertLessEqual(value, 1.0, key)
        self.assertGreater(features["onset_rate"], 0.0)

    def test_unparseable_file_is_flagged_not_faked(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "broken.mp3")
        with open(path, "wb") as handle:
            handle.write(b"esto no es audio")

        analyzer = AudioAnalyzer.__new__(AudioAnalyzer)
        analyzer.config = {}
        features = analyzer._extract_audio_features(path)

        # En vez de valores neutros inventados: error marcado y None.
        self.assertTrue(features.get("analysis_error"))
        for key in ("bpm", "energy", "valence", "danceability",
                    "acousticness", "key_confidence"):
            self.assertIsNone(features[key], key)


class CacheTests(unittest.TestCase):
    """Caché SQLite: validez por mtime/contenido y re-análisis por versión."""

    def _make_analyzer(self, directory):
        config = {
            "database": {
                "path": os.path.join(directory, "test.db"),
                "table_name": "audio_analysis",
            },
            "processing": {"resample_rate": 22050},
        }
        config_path = os.path.join(directory, "config.yaml")
        with open(config_path, "w", encoding="utf-8") as handle:
            yaml.safe_dump(config, handle)
        return AudioAnalyzer(config_path)

    def test_error_flagged_and_cached_then_revalidated_by_version(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        analyzer = self._make_analyzer(tmp.name)

        bogus = os.path.join(tmp.name, "broken.mp3")
        with open(bogus, "wb") as handle:
            handle.write(b"esto no es audio")

        # Primer análisis: el error queda registrado y persiste en la BD.
        result = analyzer.analyze_file(bogus)
        self.assertIsNotNone(result)
        self.assertTrue(result.get("analysis_error"))
        self.assertIsNone(result["energy"])

        # Segundo análisis sin cambios: caché válida (la fila de la BD
        # incluye columnas que el dict recién calculado no tiene).
        cached = analyzer.analyze_file(bogus)
        self.assertIn("sample_rate", cached)

        # Versión de análisis distinta: se fuerza el re-análisis.
        conn = sqlite3.connect(analyzer.db_path)
        conn.execute("UPDATE audio_analysis SET analysis_version = 1")
        conn.commit()
        conn.close()

        rerun = analyzer.analyze_file(bogus)
        self.assertNotIn("sample_rate", rerun)
        self.assertTrue(rerun.get("analysis_error"))
        self.assertEqual(rerun["filename"], "broken.mp3")


if __name__ == "__main__":
    unittest.main(verbosity=2)
