# MAVERICKS — Acceso remoto gratuito y seguro

MAVERICKS corre en local en `http://127.0.0.1:8765/` con la base `nba_analytics.db`
en disco local (modo WAL). Para revisar el tablero desde el móvil o compartirlo sin
coste, usa un túnel gratuito. **No** subas la base ni expongas archivos internos.

## Opción A — Cloudflare Tunnel (recomendada, sin cuenta)
1. Instala `cloudflared` (Windows): `winget install --id Cloudflare.cloudflared`
   o descarga el binario desde `https://github.com/cloudflare/cloudflared/releases`.
2. Con MAVERICKS ya corriendo en `127.0.0.1:8765`, abre otra terminal y ejecuta:
   ```
   cloudflared tunnel --url http://127.0.0.1:8765
   ```
3. `cloudflared` imprime una URL pública `https://<algo>.trycloudflare.com`.
   Ábrela en el móvil o compártela. Al cerrar el proceso, el túnel desaparece.

## Opción B — `ssh -R` (si tienes un servidor/port forwarding)
```
ssh -R 80:127.0.0.1:8765 usuario@tu-servidor
```

## Seguridad y reglas
- La BD permanece **local** (no se expone `nba_analytics.db`).
- Los partidos `live`/`final` quedan **congelados**: no se recalculan cuotas ni
  predicciones ni se sobrescriben cierres.
- **Modo solo lectura (recomendado al compartir)**: arranca con
  `MAVERICKS_READ_ONLY=1` (PowerShell: `$env:MAVERICKS_READ_ONLY="1"; python main.py`).
  Rechaza con **403** los `POST` mutantes y `/api/refresh`; la UI muestra "🔒 SOLO LECTURA".
- **Token opcional**: `MAVERICKS_TOKEN=secreto` exige cabecera `X-Auth-Token`
  (validado con `hmac.compare_digest`) para cualquier `POST`.
- **Rate-limit** en memoria por IP (`CF-Connecting-IP` o IP) en `/api/refresh`
  (3/min) y `/api/explain` (10/min); cuerpo `POST` limitado a 128 KB.
- **Cabeceras de seguridad**: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
- **Cloudflare Zero Trust (gratis)**: para compartir con control de acceso,
  protege el túnel con una política de acceso (correo/OTP) sin exponer el equipo.
- No publiques la URL si no quieres acceso externo; el túnel es efímero.
- Respaldos: `python database.py backup` genera `nba_analytics.db.bak_live`
  validado (integrity_check/foreign_key_check/conteos) con reemplazo atómico.
  El servidor también ejecuta un respaldo WAL periódico (cada ~6 h; desactivar con
  `MAVERICKS_NO_BACKUP=1`).