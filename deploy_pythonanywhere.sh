#!/usr/bin/env bash
# =====================================================================
# deploy_pythonanywhere.sh
# Ejecutar en una consola Bash de PythonAnywhere (cuenta volker).
# Copiar y pegar este bloque entero en la consola.
# =====================================================================
set -e

echo ">>> Clonando repositorio MAVERICKS..."
cd /home/volker
if [ -d MAVERICKS ]; then
  echo "MAVERICKS ya existe. Actualizando..."
  cd MAVERICKS
  git pull --rebase origin main
else
  git clone https://github.com/servandoromeroalva29sr-coder/MavericksNBA.git MAVERICKS
  cd MAVERICKS
fi

echo ">>> Descargando slim DBs con Git LFS..."
git lfs install 2>/dev/null || true
git lfs pull 2>/dev/null || true

echo ">>> Creando virtualenv con Python 3.12..."
python3.12 -m venv .venv

echo ">>> Activando e instalando dependencias..."
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-pythonanywhere.txt

echo ">>> Verificando tamaños de slim DBs..."
for f in nba_slim.db nhl_slim.db football_slim.db; do
  if [ -f "$f" ]; then
    echo "  $f: $(du -h "$f" | cut -f1)"
  else
    echo "  $f: NO ENCONTRADO (la app funcionará con estado vacío)"
  fi
done

echo ">>> ¡Listo! Ahora configura PythonAnywhere Web tab:"
echo "  - WSGI file: /var/www/volker_pythonanywhere_com_wsgi.py (contenido en pythonanywhere_wsgi.py)"
echo "  - Working directory: /home/volker/MAVERICKS"
echo "  - Python version: 3.12"
echo "  - Variables de entorno:"
echo "      MAVERICKS_READ_ONLY=1"
echo "      MAVERICKS_TZ=America/Caracas"
echo "      MAVERICKS_NO_BACKUP=1"
echo "      MAVERICKS_DB=/home/volker/MAVERICKS/nba_slim.db"
echo "      MAVERICKS_NHL_DB=/home/volker/MAVERICKS/nhl_slim.db"
echo "      MAVERICKS_FOOTBALL_DB=/home/volker/MAVERICKS/football_slim.db"
