FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends gcc build-essential sqlite3 ca-certificates && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# nba_slim.db via Git LFS: si el contexto trae solo el puntero (<1 MB) o no
# trae el archivo, descargarlo completo en el BUILD y validar integridad.
RUN python3 -c "import os,urllib.request; p='nba_slim.db'; sz=os.path.getsize(p) if os.path.exists(p) else 0; print('slim presente (%d bytes)'%sz if sz>=1000000 else 'descargando slim...'); urllib.request.urlretrieve('https://media.githubusercontent.com/media/servandoromeroalva29sr-coder/MavericksNBA/main/nba_slim.db', p) if sz<1000000 else None"
RUN sqlite3 nba_slim.db "PRAGMA integrity_check;" | grep -qx ok && echo "slim integrity ok"

ENV MAVERICKS_READ_ONLY=1 \
    HOST=0.0.0.0 \
    MAVERICKS_DB=/app/nba_slim.db \
    MAVERICKS_NO_BROWSER=1

EXPOSE 8765

# Arranque directo con Python: sin depender de scripts .sh ejecutables.
CMD ["python", "main.py"]
