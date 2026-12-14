# publicar_slim.ps1
# Publica nba_slim.db (generado desde nba_analytics.db) a GitHub y reinicia
# la maquina de Fly.io para que produccion refleje las lineas y marcadores
# registrados en local. Costo $0. No toca web_app.py, entrypoint.sh, motor
# cuantitativo, snapshots FROZEN ni reglas de mercado NBA.
$ErrorActionPreference = "Stop"
Set-StrictMode -Version 1.0

Write-Host "=== publicar_slim.ps1 ==="

# 1. Consolidar WAL de SQLite
$localDb = "nba_analytics.db"
if (-not (Test-Path -LiteralPath $localDb)) {
    Write-Error "No se encontro $localDb en $(Get-Location)"
    exit 1
}
Write-Host "Consolidando WAL de SQLite..."
$wal = python -c "import sqlite3;c=sqlite3.connect('$localDb');print(c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone());c.close()" 2>&1
if ($LASTEXITCODE -ne 0) { Write-Error "Fallo consolidando WAL`n$wal"; exit 1 }
Write-Host "WAL consolidado: $wal"

# 2. Generar nba_slim.db (script temporal de Python)
$slimDb = "nba_slim.db"
$pyGen = @"
import sqlite3, os, shutil
src = '$localDb'
dst = '$slimDb'
if os.path.exists(dst):
    os.remove(dst)
shutil.copy2(src, dst)
c = sqlite3.connect(dst)
essential = {"games","market_lines","market_lines_history","predictions",
    "teams","team_stats","daily_top3","daily_parlay","parlays",
    "model_weights","ruleset_versions","settings_meta",
    "injuries_log","training_samples"}
tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
for t in tables:
    if t == "sqlite_sequence":
        continue
    if t not in essential:
        c.execute("DROP TABLE IF EXISTS " + t)
# injuries_log deduplicado: ultimo snapshot por partido/jugador/equipo
# (la tabla acumula cientos de miles de snapshots; sin esto la slim de
# Render quedaba sin bajas y las probs/EV diferian del local).
if "injuries_log" in tables:
    c.execute("DELETE FROM injuries_log WHERE id NOT IN "
              "(SELECT MAX(id) FROM injuries_log GROUP BY game_id, player_name, team_abbr)")
c.commit()
c.execute("VACUUM")
print(c.execute("PRAGMA integrity_check").fetchone()[0])
c.close()
size = os.path.getsize(dst) / (1024 * 1024)
print("SIZE:" + str(round(size, 2)))
"@
$pyGen | Out-File -FilePath "C:\Users\Jose\AppData\Local\Temp\kilo\gen_slim.py" -Encoding utf8
$genOut = python "C:\Users\Jose\AppData\Local\Temp\kilo\gen_slim.py" 2>&1
Write-Host $genOut
$integrityLine = ($genOut | Select-String -Pattern "^ok$")
$sizeLine = ($genOut | Select-String -Pattern "^SIZE:")
if (-not $integrityLine) { Write-Error "integrity_check no retorno ok"; exit 1 }
$sizeMB = ($sizeLine.ToString() -replace "^SIZE:","").Trim()
Write-Host "Integridad: ok | Tamano: $sizeMB MB"

# 3. Git: add, commit (si hay cambios), pull para integrar remoto, push
git add nba_slim.db
$status = git status --short -- nba_slim.db
if ($status) {
    Write-Host "Hay cambios en nba_slim.db. Haciendo commit..."
    git commit -m "chore: update nba_slim.db"

    # Integrar cambios del remoto antes de push (evitar rechazo por no-fast-forward)
    Write-Host "Integrando cambios remotos..."
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    git fetch origin main 2>$null
    $fetchExit = $LASTEXITCODE
    $ErrorActionPreference = $prevEAP
    if ($fetchExit -ne 0) { Write-Error "Fallo git fetch"; exit 1 }

    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $mergeOutput = git merge origin/main 2>&1
    $mergeExit = $LASTEXITCODE
    $ErrorActionPreference = $prevEAP
    if ($mergeExit -ne 0) {
        # Puede haber conflicto en nba_slim.db (binario). Resolver con --ours (nuestra version)
        Write-Host "Conflicto de merge detectado. Resolviendo con version local..."
        $checkout = git checkout --ours nba_slim.db 2>&1
        if ($LASTEXITCODE -ne 0) { Write-Error "Fallo resolver conflicto`n$checkout"; exit 1 }
        git add nba_slim.db
        $commitMerge = git commit --no-edit 2>&1
        if ($LASTEXITCODE -ne 0) { Write-Error "Fallo commit de merge`n$commitMerge"; exit 1 }
        Write-Host "Conflicto resuelto y commitado."
    }

    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $push = git push origin main 2>&1
    $pushExit = $LASTEXITCODE
    $ErrorActionPreference = $prevEAP
    if ($pushExit -ne 0) {
        Write-Error "Fallo el push a GitHub`n$push"
        exit 1
    }
    Write-Host "Push a GitHub completado."
} else {
    Write-Host "No hay cambios en nba_slim.db. Se omite commit/push."
}

# 4. Reiniciar maquina en Fly.io
Write-Host "Reiniciando maquina d8959e4f156e08 en mavericks-nba-prediccion..."
$prevEAP = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$restart = flyctl machine restart d8959e4f156e08 -a mavericks-nba-prediccion 2>&1
$restartExit = $LASTEXITCODE
$ErrorActionPreference = $prevEAP
if ($restartExit -ne 0) { Write-Error "Fallo reinicio de maquina`n$restart"; exit 1 }
Write-Host "Maquina reiniciada."

# 5. Verificar HTTP 200 en produccion
Write-Host "Verificando https://mavericks-nba-prediccion.fly.dev/ ..."
$pyHttp = @"
import urllib.request
try:
    r = urllib.request.urlopen('https://mavericks-nba-prediccion.fly.dev/', timeout=30)
    print(r.status)
except Exception as e:
    print('ERR:' + str(e))
"@
$pyHttp | Out-File -FilePath "C:\Users\Jose\AppData\Local\Temp\kilo\check_http.py" -Encoding utf8
$http = python "C:\Users\Jose\AppData\Local\Temp\kilo\check_http.py" 2>&1
if ($http -eq "200") {
    Write-Host "OK: produccion responde HTTP 200"
} else {
    Write-Error "Produccion no responde 200: $http"
    exit 1
}

Write-Host "=== publicar_slim.ps1 completado ==="
