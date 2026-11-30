# MAVERICKS 24/7 gratis (acceso siempre)

La app corre en un PaaS gratuito; la BD SQLite persiste en un **volumen**.

## Opción A — Fly.io (recomendado: free + volumen 3 GB)
1. Instala flyctl: `winget install --id Flyctl.flyctl` (o `iwr https://fly.io/install.ps1 -useb | iex`).
2. `fly auth signup` (gratis) y `fly launch --no-deploy` (detecta Dockerfile/fly.toml).
3. Crea el volumen: `fly volumes create mavericks_data --size 1`.
4. `fly deploy`.
5. Abre `https://mavericks-nba.fly.dev` (o el nombre que asigne). BD en `/data` persistente.

Variables ya en `fly.toml`: `MAVERICKS_READ_ONLY=1`, `MAVERICKS_DB=/data/nba_analytics.db`.

## Opción B — Render / Railway
- Sube el repo a GitHub y crea un **Web Service** desde el Dockerfile.
- Añade variable `MAVERICKS_DB=/data/nba_analytics.db` y un **Disk/Volume** montado en `/data` (Render Disk puede ser de pago; Railway incluye volumen con su crédito).
- Start command: `python main.py` (HOST/PORT por env; Render inyecta `PORT`).

## Seguridad
- `MAVERICKS_READ_ONLY=1` → POST bloqueados (403); nadie edita líneas/cierres.
- `MAVERICKS_TOKEN=secreto` (opcional) → exige `X-Auth-Token` para POST.
- La BD vive en el volumen; no se expone.

## Notas
- Sin `ODDS_API_KEY` (fuentes públicas).
- 100% mercados de equipo; congelamiento pre-partido intacto.
- Free tier puede dormir/limitar; Fly.io shared-cpu-1x suele mantener 24/7 con el volumen.