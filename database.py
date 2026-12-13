#!/usr/bin/env python3
"""Módulo de base de datos SQLite para caché de análisis."""

import sqlite3
import json
import yaml
import os
from typing import Dict, List, Optional


class MusicDatabase:
    """Clase para gestionar la base de datos SQLite de análisis musical."""
    
    def __init__(self, config_path: str = "config/config.yaml"):
        """Inicializa la conexión a la base de datos."""
        self.config = self._load_config(config_path)
        self.db_path = self.config.get("database", {}).get("path", "")

        # Crear directorio para la base de datos si no existe
        db_dir = os.path.dirname(self.db_path)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir)
        
        # Inicializar conexión
        self.conn = None
        self._init_database()
    
    def _load_config(self, config_path: str) -> dict:
        """Carga la configuración."""
        with open(config_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)

    @staticmethod
    def _serialize(value):
        """Convierte listas/dicts a JSON para poder guardarlos en SQLite."""
        if value is None:
            return None
        if isinstance(value, (list, tuple, dict)):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, set):
            return json.dumps(sorted(value), ensure_ascii=False)
        return value

    @staticmethod
    def _ensure_columns(cursor, table: str, columns: Dict[str, str]):
        """Añade columnas que falten en una tabla existente (migración simple)."""
        existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
        for name, col_type in columns.items():
            if name not in existing:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}")
    
    def _init_database(self):
        """Inicializa la base de datos y crea las tablas necesarias."""
        if not self.db_path:
            return
        
        # Conectar a la base de datos
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        
        # Crear cursor
        cursor = self.conn.cursor()
        
        # Crear tabla de análisis de audio
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audio_analysis (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filepath TEXT UNIQUE NOT NULL,
                filename TEXT NOT NULL,
                duration REAL,
                sample_rate INTEGER,
                bit_depth INTEGER,
                channels INTEGER,
                valence REAL,
                energy REAL,
                acousticness REAL,
                instrumentalness REAL,
                liveness REAL,
                danceability REAL,
                tempo REAL,
                loudness REAL,
                key INTEGER,
                mode INTEGER,
                time_signature INTEGER,
                year INTEGER,
                genre TEXT,
                confidence REAL,
                analysis_timestamp TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                bpm REAL,
                tonality INTEGER,
                genres TEXT,
                file_hash TEXT,
                file_size INTEGER,
                mtime INTEGER,
                analyzed_at TEXT
            )
        ''')
        
        # Migración: añadir columnas que falten en bases de datos antiguas
        self._ensure_columns(cursor, 'audio_analysis', {
            'bpm': 'REAL',
            'tonality': 'INTEGER',
            'genres': 'TEXT',
            'file_hash': 'TEXT',
            'file_size': 'INTEGER',
            'mtime': 'INTEGER',
            'analyzed_at': 'TEXT',
            'key_confidence': 'REAL',
            'dynamic_range': 'REAL',
            'onset_rate': 'REAL',
            'analysis_error': 'TEXT',
            'analysis_version': 'INTEGER',
        })
        
        # Crear tabla de clasificaciones
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS classifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filepath TEXT NOT NULL,
                filename TEXT NOT NULL,
                mood_category TEXT,
                activity_category TEXT,
                decade_category TEXT,
                genre_combination TEXT,
                confidence REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Crear tabla de playlists
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_name TEXT NOT NULL,
                playlist_path TEXT NOT NULL,
                category TEXT,
                song_count INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Crear índice para búsquedas rápidas
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_audio_filepath ON audio_analysis(filepath)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_audio_filename ON audio_analysis(filename)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_classifications_mood ON classifications(mood_category)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_classifications_activity ON classifications(activity_category)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_playlists_name ON playlists(playlist_name)
        ''')
        
        self.conn.commit()
    
    def save_classification(self, filepath: str, classification_data: Dict) -> Optional[int]:
        """Guarda una clasificación en la base de datos."""
        
        if not self.conn:
            return None
        
        cursor = self.conn.cursor()
        
        try:
            # Reemplazar la clasificación previa del mismo archivo (upsert lógico)
            cursor.execute('DELETE FROM classifications WHERE filepath = ?', (filepath,))
            cursor.execute('''
                INSERT INTO classifications (
                    filepath, filename, mood_category, activity_category,
                    decade_category, genre_combination, confidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (
                filepath,
                self._serialize(classification_data.get('filename', '')),
                self._serialize(classification_data.get('mood_category', '')),
                self._serialize(classification_data.get('activity_category', '')),
                self._serialize(classification_data.get('decade_category', '')),
                self._serialize(classification_data.get('genre_combination', '')),
                classification_data.get('confidence', 0)
            ))
            
            self.conn.commit()
            return cursor.lastrowid
            
        except sqlite3.Error as e:
            print(f"Error guardando clasificación de {filepath}: {e}")
            self.conn.rollback()
            return None
    
    def get_all_analyses(self) -> List[Dict]:
        """Obtiene todos los análisis."""
        
        if not self.conn:
            return []
        
        cursor = self.conn.cursor()
        
        cursor.execute('SELECT * FROM audio_analysis ORDER BY created_at DESC')
        
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    
    def save_playlist(self, playlist_data: Dict) -> Optional[int]:
        """Guarda una playlist en la base de datos."""
        
        if not self.conn:
            return None
        
        cursor = self.conn.cursor()
        
        try:
            # Reemplazar playlist previa con la misma ruta (upsert lógico)
            cursor.execute('DELETE FROM playlists WHERE playlist_path = ?',
                           (playlist_data.get('playlist_path', ''),))
            cursor.execute('''
                INSERT INTO playlists (
                    playlist_name, playlist_path, category, song_count
                ) VALUES (?, ?, ?, ?)
            ''', (
                playlist_data.get('playlist_name', ''),
                playlist_data.get('playlist_path', ''),
                playlist_data.get('category', ''),
                playlist_data.get('song_count', 0)
            ))
            
            self.conn.commit()
            return cursor.lastrowid
            
        except sqlite3.Error as e:
            print(f"Error guardando playlist {playlist_data.get('playlist_name')}: {e}")
            self.conn.rollback()
            return None
    
    def close(self):
        """Cierra la conexión a la base de datos."""
        if self.conn:
            self.conn.close()
            self.conn = None


if __name__ == "__main__":
    db = MusicDatabase()
    print("MusicDatabase inicializado correctamente")
    print(f"Ruta de la base de datos: {db.db_path}")
    db.close()
