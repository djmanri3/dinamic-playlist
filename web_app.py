#!/usr/bin/env python3
"""API web del generador de playlists: rutas HTTP y trabajos en segundo plano.

La lógica del pipeline está en ``pipeline.py``.
"""

import os
import uuid
import traceback
import threading
from datetime import datetime

import yaml
from flask import Flask, render_template, request, jsonify, send_file, send_from_directory
from werkzeug.utils import secure_filename

from pipeline import CONFIG_PATH, run_pipeline

app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key-here'
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max

UPLOAD_FOLDER = '/tmp/uploads'
ALLOWED_EXTENSIONS = {'mp3', 'flac', 'wav', 'ogg'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

JOBS = {}
JOBS_LOCK = threading.Lock()
PROCESS_LOCK = threading.Lock()   # solo un proceso a la vez

MAX_LOG_LINES = 4000
MAX_KEPT_JOBS = 10

# Playlists generadas por esta instancia (permiten descarga fuera del proyecto).
GENERATED_PLAYLISTS = set()
GENERATED_LOCK = threading.Lock()


def allowed_file(filename):
    """Verifica si el archivo tiene una extensión permitida."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# --- Utilidades de trabajos -------------------------------------------------
def _new_job():
    return {
        'id': None,
        'status': 'queued',
        'message': 'En cola...',
        'done': 0,
        'total': 0,
        'percent': 0,
        'logs': [],
        'result': None,
        'error': None,
        'started_at': datetime.now().isoformat(),
        'finished_at': None,
    }


def _job_log(job, message, level='info'):
    entry = {
        'time': datetime.now().strftime('%H:%M:%S'),
        'level': level,
        'message': str(message),
    }
    with JOBS_LOCK:
        logs = job.setdefault('logs', [])
        logs.append(entry)
        if len(logs) > MAX_LOG_LINES:
            del logs[:len(logs) - MAX_LOG_LINES]


def _job_progress(job, done, total, message=None):
    with JOBS_LOCK:
        job['done'] = done
        job['total'] = total
        job['percent'] = int(done * 100 / total) if total else 0
        if message:
            job['message'] = message


def _prune_jobs():
    """Mantiene solo los últimos trabajos terminados."""
    with JOBS_LOCK:
        finished = [
            (job.get('finished_at') or '', job_id)
            for job_id, job in JOBS.items()
            if job.get('status') in ('done', 'error')
        ]
        finished.sort()
        for _stamp, job_id in finished[:-MAX_KEPT_JOBS]:
            JOBS.pop(job_id, None)


def _register_generated(playlists):
    """Autoriza la descarga de las playlists creadas en este proceso."""
    with GENERATED_LOCK:
        for item in playlists or []:
            path = item['path'] if isinstance(item, dict) else item
            GENERATED_PLAYLISTS.add(os.path.abspath(path))


# --- Rutas ------------------------------------------------------------------
@app.route('/')
def index():
    """Página principal con formulario de configuración."""
    return render_template('index.html')


@app.route('/favicon.png')
def favicon():
    """Sirve el favicon de la aplicación desde templates/favicon.png."""
    return send_from_directory(
        os.path.join(app.root_path, app.template_folder),
        'favicon.png',
        mimetype='image/png',
    )


@app.route('/favicon.ico')
def favicon_ico():
    """Compatibilidad con navegadores que solicitan /favicon.ico."""
    return favicon()


@app.route('/api/config', methods=['GET'])
def get_config():
    """Obtiene la configuración actual."""
    config_path = request.args.get('config', CONFIG_PATH)

    if not os.path.exists(config_path) or len(config_path) > 200:
        config_path = CONFIG_PATH

    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        return jsonify({'success': True, 'config': config})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/upload', methods=['POST'])
def upload_files():
    """Sube archivos de música."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No se encontró ningún archivo'}), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify({'success': False, 'error': 'Nombre de archivo vacío'}), 400

    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(filepath)
        return jsonify({'success': True, 'filename': filename, 'filepath': filepath})

    return jsonify({'success': False, 'error': 'Tipo de archivo no permitido'}), 400


@app.route('/api/process', methods=['POST'])
def process_files():
    """Procesa archivos de música y genera playlists (modo síncrono)."""
    data = request.get_json(silent=True) or {}

    try:
        result = run_pipeline(
            data.get('music_dir', 'music/'),
            data.get('output_dir', 'music/playlist-dinamic/'),
            data.get('config'),
            log=lambda message, level='info': print(f'[{level}] {message}'),
        )
        _register_generated(result['playlists'])
        return jsonify(result)
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/process_job', methods=['POST'])
def start_process_job():
    """Inicia el proceso en segundo plano y devuelve un id de trabajo."""
    data = request.get_json(silent=True) or {}

    if not PROCESS_LOCK.acquire(blocking=False):
        return jsonify({
            'success': False,
            'error': 'Ya hay un proceso en marcha. Espera a que termine.',
        }), 409

    _prune_jobs()
    job_id = uuid.uuid4().hex[:12]
    job = _new_job()
    job['id'] = job_id
    with JOBS_LOCK:
        JOBS[job_id] = job

    thread = threading.Thread(target=_run_job, args=(job_id, data), daemon=True)
    try:
        thread.start()
    except Exception as e:
        PROCESS_LOCK.release()
        with JOBS_LOCK:
            JOBS.pop(job_id, None)
        return jsonify({'success': False, 'error': str(e)}), 500

    return jsonify({'success': True, 'job_id': job_id})


@app.route('/download')
def download_playlist():
    """Descarga una playlist generada (rutas permitidas verificadas)."""
    requested = request.args.get('path', '')
    if not requested:
        return 'Ruta no especificada', 400

    abs_path = os.path.abspath(requested)
    project_prefix = os.path.abspath(os.path.dirname(__file__)) + os.sep

    if not abs_path.lower().endswith(('.m3u8', '.m3u')):
        return 'Formato no permitido', 400

    with GENERATED_LOCK:
        generated = abs_path in GENERATED_PLAYLISTS

    if not generated and not abs_path.startswith(project_prefix):
        return 'Archivo no encontrado', 404

    if not os.path.isfile(abs_path):
        return 'Archivo no encontrado', 404

    return send_file(abs_path, as_attachment=True)


@app.route('/api/job/<job_id>', methods=['GET'])
def get_job(job_id):
    """Devuelve el estado, progreso y log de un trabajo."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return jsonify({'success': False, 'error': 'Trabajo no encontrado'}), 404
        snapshot = {
            'success': True,
            'id': job.get('id'),
            'status': job.get('status'),
            'message': job.get('message'),
            'done': job.get('done'),
            'total': job.get('total'),
            'percent': job.get('percent'),
            'logs': list(job.get('logs', [])),
            'result': job.get('result'),
            'error': job.get('error'),
            'started_at': job.get('started_at'),
            'finished_at': job.get('finished_at'),
        }
    return jsonify(snapshot)


def _run_job(job_id, data):
    """Ejecuta el pipeline en un hilo y actualiza el estado del trabajo."""
    with JOBS_LOCK:
        job = JOBS[job_id]
        job['status'] = 'running'
        job['message'] = 'Iniciando...'

    def log(message, level='info'):
        _job_log(job, message, level)

    def progress(done, total, message=None):
        _job_progress(job, done, total, message)

    try:
        result = run_pipeline(
            data.get('music_dir', 'music/'),
            data.get('output_dir', 'music/playlist-dinamic/'),
            data.get('config'),
            log=log,
            progress=progress,
        )
        _register_generated(result['playlists'])
        with JOBS_LOCK:
            job['result'] = result
            job['status'] = 'done'
            job['message'] = 'Completado'
            job['percent'] = 100
            job['finished_at'] = datetime.now().isoformat()
    except Exception as e:
        traceback.print_exc()
        log(f'Error: {e}', 'error')
        with JOBS_LOCK:
            job['status'] = 'error'
            job['error'] = str(e)
            job['message'] = 'Error'
            job['finished_at'] = datetime.now().isoformat()
    finally:
        PROCESS_LOCK.release()


if __name__ == '__main__':
    app.run(debug=True, use_reloader=False, host='0.0.0.0', port=5000)
