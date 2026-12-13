FROM python:3.12-slim

# Dependencias del sistema (sqlite3 para chequeos del entrypoint)
RUN apt-get update && apt-get install -y --no-install-recommends gcc build-essential sqlite3 wget ca-certificates && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Entrypoint sin git en runtime: normalizar a LF y dar permisos de ejecucion
COPY entrypoint.sh .
RUN sed -i 's/\r$//' entrypoint.sh && chmod +x entrypoint.sh

COPY . .

# nba_slim.db via Git LFS: si el clone trajo solo el puntero (<1 MB) o no
# existe en el contexto, descargar el objeto completo desde GitHub media
# y validar su integridad durante el build.
RUN python3 -c "import os,urllib.request; p='nba_slim.db'; sz=os.path.getsize(p) if os.path.exists(p) else 0; print('slim presente (%d bytes)'%sz if sz>=1000000 else 'descargando slim...'); urllib.request.urlretrieve('https://media.githubusercontent.com/media/servandoromeroalva29sr-coder/MavericksNBA/main/nba_slim.db', p) if sz<1000000 else None"
RUN sqlite3 nba_slim.db "PRAGMA integrity_check;" | grep -qx ok && echo "slim integrity ok"

# Defaults seguros para Render Free (512 MB): solo lectura y host publico.
# Render inyecta PORT en runtime; el codigo lo usa con fallback 8765.
ENV MAVERICKS_READ_ONLY=1 \
    HOST=0.0.0.0 \
    MAVERICKS_DB=/app/nba_slim.db \
    MAVERICKS_NO_BROWSER=1

EXPOSE 8765

ENTRYPOINT ["./entrypoint.sh"]
