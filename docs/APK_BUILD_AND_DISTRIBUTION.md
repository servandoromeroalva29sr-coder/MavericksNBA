# MAVERICKS V3.0 — Compilación y distribución del APK (Capacitor / Android)

Modo de acceso directo para un grupo de amigos: **sin login, sin registro, sin gestión de usuarios**.
La app web se sirve desde `web/` (PWA) y se empaqueta como APK instalable con Capacitor.

> ⚠️ Seguridad: nunca commitear `.jks`, `.keystore`, `.key`, `local.properties`, `node_modules/` ni binarios `.apk`/`.aab`. El `MAVERICKS_TOKEN` del operador **nunca** se embebe en el frontend ni en el APK.

---

## 1. Requisitos

| Herramienta | Versión mínima | Nota |
|-------------|----------------|------|
| Node.js | >= 18 | Para Capacitor CLI |
| npm | incluido con Node | |
| Android Studio | Flamingo o superior | SDK 34, build-tools |
| JDK | 17 | Gradle 8.7, AGP 8.5.2 y compileSdk 34 |
| Python 3.12 | — | Backend MAVERICKS (se ejecuta por separado) |

---

## 2. Estructura del wrapper móvil

```
mobile/
  package.json                 # Capacitor 6.2.4 (dev only, no se commitea node_modules/)
  capacitor.config.json        # appId y webDir="web-build", sin server.url obligatoria
  android/
    gradlew, gradle/wrapper/   # wrapper Gradle 8.7 versionado
    app/src/main/AndroidManifest.xml           # permisos INTERNET, cleartext solo LAN/túnel
    app/src/main/res/xml/network_security_config.xml  # cleartext solo localhost/privados/ngrok
    app/src/main/java/com/mavericks/matchcenter/MainActivity.java
    app/src/main/res/values/{strings,styles}.xml
    build.gradle, settings.gradle              # proyecto Android/Capacitor
```

`web/` contiene la PWA (HTML/CSS/JS/service-worker/manifest) y su plantilla Jinja para el servidor de escritorio. Antes de sincronizar Android, `scripts/prepare_mobile_web.py` copia sus assets a `mobile/web-build/`, renderiza `index.html` con la fecha del snapshot móvil y conserva intacta la PWA de escritorio. `app.js` carga los datos de `assets/mobile-snapshot.json` en la APK.

---

## 3. Pasos para generar el APK de prueba (`assembleDebug`)

Desde la raíz del reposorio (PowerShell):

```powershell
# 1) Entrar al wrapper móvil
cd mobile

# 2) Instalar dependencias de Capacitor (solo local; node_modules NO se commitea)
npm install

# 3) Desde la raíz del repositorio, exportar el snapshot y preparar/sincronizar webDir móvil
cd ..
python scripts/export_static_state.py --no-sync --output web/assets/mobile-snapshot.json
cd mobile
npm run sync

# 4) Abrir en Android Studio (opcional, para firmar/revisar)
npx cap open android
```

Compilar el APK debug con el wrapper incluido:

```powershell
cd mobile/android
.\gradlew.bat :app:assembleDebug --no-daemon --stacktrace
```

Resultado: `mobile/android/app/build/outputs/apk/debug/app-debug.apk`

En GitHub Actions, un push a `main` que cambie `mobile/`, `web/`, los exportadores del snapshot o este workflow compila y publica el artefacto `mavericks-debug-apk`. El job verifica que `app-debug.apk` exista y no esté vacío antes de subirlo.

> El APK no configura `server.url` y no fuerza `127.0.0.1:8765`: muestra el snapshot incluido dentro del APK sin depender del backend local. Para consultar la versión estática más reciente desde cualquier móvil, abre https://servandoromeroalva29sr-coder.github.io/MavericksNBA/. La UI permite configurar opcionalmente otra URL backend por `localStorage` (`mavericks-api-base`) para funciones en vivo.

---

## 4. Pasos para generar el APK firmado (release)

**Nunca commitear el keystore.** Créalo fuera del repositorio:

```powershell
keytool -genkeypair -v -keystore C:\ruta\fuera\del\repo\mavericks.keystore -alias mavericks -keyalg RSA -keysize 2048 -validity 10000
```

Configurar firma en `mobile/android/app/build.gradle` (sección `release.signingConfig`) o mediante `local.properties` (no se commitea). Luego:

```powershell
cd mobile/android
./gradlew assembleRelease
```

Resultado: `mobile/android/app/build/outputs/apk/release/app-release-unsigned.apk`
Firmar con `apksigner` y alinear con `zipalign` antes de distribuir.

---

## 5. Instalación lateral (sideload) para amigos

1. En el Android del amigo: **Ajustes > Seguridad > Instalar apps desconocidas** → permitir la fuente desde la que se enviará el APK (navegador, Telegram, Drive, etc.).
2. Enviar `app-debug.apk` (o el release firmado) al amigo.
3. Abrir el APK y aceptar la instalación. **Play Protect** puede advertir "No se reconoce el desarrollador" en APKs no firmados con Play: tocar "Instalar de todas formas" (solo APKs de confianza del grupo).
4. Al instalar una versión nueva (v2): instalar el nuevo APK sobre el anterior (mismo `packageId` y misma firma si es release) para conservar datos/localStorage.

> Nota: el APK debug no se actualiza automáticamente. Para cambiar de versión, reinstalar el APK nuevo.

---

## 6. Configuración del backend accesible desde el APK

El backend MAVERICKS es opcional para leer los picks congelados incluidos en el snapshot o para consultar el espejo estático de GitHub Pages. Solo se necesita para funciones en vivo:

- Red Wi-Fi local: usar la IP privada del anfitrión (p. ej. `http://192.168.1.45:8765`).
- Túnel público (ngrok / cloudflare): usar la URL del túnel.
- En `capacitor.config.json`: `server.url`.
- Sobrecarga opcional desde la UI (sin recompilar): `localStorage.setItem("mavericks-api-base", "http://IP:PUERTO")` y recargar la app.

El backend debe ejecutarse con `python main.py` y estar accesible desde la red del móvil (Firewall de Windows permitiendo el puerto).

---

## 7. Checklist de seguridad y distribución

- [ ] `MAVERICKS_TOKEN` no está embebido en `web/` ni en `mobile/`.
- [ ] `.jks` / `.keystore` / `.key` fuera del repositorio y no commiteados.
- [ ] `node_modules/`, `.gradle/`, `build/`, `*.apk`, `*.aab` en `.gitignore`.
- [ ] `network_security_config.xml`: cleartext **solo** para hosts privados/túneles; en producción quitar `cleartextTrafficPermitted` y usar HTTPS.
- [ ] Lectura de picks/estado/CLV funciona sin token (endpoints GET abiertos).
- [ ] `POST /api/reanalyze` devuelve `401/403` si no hay `X-Auth-Token`; la UI muestra "Solo lectura / Requiere token de operador" sin abrir modal de login.
- [ ] `*.db` y `nba_analytics.db.bak` del servidor **no** viajan en el APK.

---

## 8. Limitaciones conocidas

- El reanálisis automático T-30m corre en el servidor/worker, no en el APK.
- El reanálisis manual desde la APK requiere que el operador configure `MAVERICKS_TOKEN` en el servidor y envíe el token mediante `X-Auth-Token` (fuera del APK).
- Sin red, el APK muestra la versión en caché del service worker y los logos se degradan a iniciales (fallback local).
