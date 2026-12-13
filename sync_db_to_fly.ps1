# sync_db_to_fly.ps1
# Sincroniza de forma segura nba_analytics.db (local) hacia el volumen persistente de Fly.io.
# Reglas estrictas: NO tocar web_app.py, motor cuantitativo, snapshots FROZEN ni reglas de mercado NBA.
# NO subir .db-wal ni .db-shm sueltos: se consolida el WAL de SQLite antes de transferir.
$ErrorActionPreference = "Stop"
Set-StrictMode -Version 1.0

Write-Host "=== sync_db_to_fly.ps1 ==="

# 1. Verificar ruta y datos locales
$localDb = "nba_analytics.db"
if (-not (Test-Path -LiteralPath $localDb)) {
    Write-Error "No se encontr� el archivo local $localDb en $(Get-Location)"
    exit 1
}
$size = (Get-Item -LiteralPath $localDb).Length
if ($size -eq 0) {
    Write-Error "$localDb est� vac�o (0 bytes)"
    exit 1
}
Write-Host "OK: $localDb existe ($size bytes)"

# 2. Consolidar SQLite WAL: volcar .db-wal pendiente al .db principal
Write-Host "Consolidando WAL de SQLite (PRAGMA wal_checkpoint(TRUNCATE))..."
$walResult = python -c "import sqlite3;c=sqlite3.connect('$localDb');print(c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone());c.close()" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "Fallo al consolidar el WAL de SQLite`n$walResult"
    exit 1
}
Write-Host "WAL consolidado: $walResult"

# 3. Detectar la ruta remota del volumen desde fly.toml ([mounts]) y normalizar a barras /
$flyToml = "fly.toml"
if (-not (Test-Path -LiteralPath $flyToml)) {
    Write-Error "No se encontr� fly.toml"
    exit 1
}
$m = Select-String -Pattern 'destination\s*=' -Path $flyToml | Select-Object -First 1
if (-not $m) {
    Write-Error "No se encontr� 'destination' en la secci�n [mounts] de fly.toml"
    exit 1
}
$remoteDir = ($m.Line -split '=')[1].Trim().Trim('"').Replace('\','/')
$remotePath = "$remoteDir/nba_analytics.db"
Write-Host "Ruta remota detectada: $remotePath"

# 4. Iniciar la m�quina si est� detenida (plan trial la apaga cada ~5 min)
$machineId = "d8959e4f156e08"
Write-Host "Verificando/iniciando m�quina $machineId ..."
$startResult = flyctl machine start $machineId -a mavericks-nba-prediccion 2>&1
if ($LASTEXITCODE -ne 0) {
    # Puede fallar si ya est� iniciada; no es crítico, se intenta seguir
    Write-Host "Aviso al iniciar m�quina (posiblemente ya estaba arriba): $startResult"
}
# Esperar a que la m�quina sea alcanzable (m�ximo ~90 s)
$reachable = $false
for ($i = 0; $i -lt 18; $i++) {
    $st = flyctl status -a mavericks-nba-prediccion 2>&1
    if ($st -match "started") { $reachable = $true; break }
    Write-Host "Esperando a que la m�quina inicie... ($i)"
    Start-Sleep -Seconds 5
}
if (-not $reachable) {
    Write-Error "La m�quina no alcanzable tras esperar"
    exit 1
}
Write-Host "M�quina alcanzable (started)."

# 5. Subir la base de datos por SFTP (solo el .db consolidado, sin .db-wal/.db-shm sueltos)
Write-Host "Subiendo $localDb a $remotePath mediante flyctl sftp shell ..."
$sftpCommands = @(
    "put `"$localDb`" `"$remotePath`"",
    "bye"
)
$sftpResult = $sftpCommands | flyctl sftp shell -a mavericks-nba-prediccion 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "Fallo la subida SFTP`n$sftpResult"
    exit 1
}
Write-Host "Subida SFTP completada:"
$sftpResult

# 6. Reiniciar la m�quina para recargar la BD actualizada (modo solo lectura)
Write-Host "Reiniciando m�quina $machineId ..."
$restartResult = flyctl machine restart $machineId -a mavericks-nba-prediccion 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "Fallo el reinicio de la m�quina`n$restartResult"
    exit 1
}
Write-Host "Reinicio completado:"
$restartResult

Write-Host "=== Sincronizaci�n completada ==="
