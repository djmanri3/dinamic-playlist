#!/bin/bash
# Script para iniciar la aplicación web de generación de playlists

echo "=========================================="
echo "  Generador de Playlists - Web App"
echo "=========================================="
echo ""

# Verificar si Flask está instalado
if ! python3 -c "import flask" 2>/dev/null; then
    echo "Instalando Flask..."
    pip3 install flask
fi

# Crear directorios necesarios
mkdir -p music/
mkdir -p playlists/
mkdir -p /tmp/uploads

# Iniciar la aplicación web
echo ""
echo "Iniciando servidor web en http://localhost:5000"
echo "Presiona Ctrl+C para detener el servidor"
echo ""

python3 web_app.py
