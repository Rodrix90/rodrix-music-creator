# Rodrix Music Creator Android — Guía de Compilación

Proyecto Android oficial de **RODRIX MUSIC CREATOR 4.0 / RODRIX MUSIC EXPERIENCE** (`com.rodrix.musiccreator`).

## Requisitos

- **JDK 17 / 21** (recomendado: JetBrains Runtime incluido en Android Studio, p. ej. `C:\Program Files\Android\Android Studio\jbr`).
- **Android SDK** con `compileSdk 35`, `targetSdk 35`, `minSdk 24` y `build-tools 35+`.
- **Gradle Wrapper 8.12** incluido (`./gradlew` / `gradlew.bat`).

## Configuración local

Crear `android/local.properties` (archivo ignorado por Git) apuntando al SDK local:

```properties
sdk.dir=C\:\\Users\\<USUARIO>\\AppData\\Local\\Android\\Sdk
```

## Compilación de APK

Desde la carpeta `android/`:

```bash
# Linux / macOS
./gradlew assembleDebug --no-daemon

# Windows (PowerShell)
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
.\gradlew.bat assembleDebug --no-daemon
```

El APK compilado se genera en:

`android/app/build/outputs/apk/debug/app-debug.apk`

## Pruebas unitarias JVM

```bash
.\gradlew.bat testDebugUnitTest --no-daemon
```

> Nota Windows: si la ruta del workspace contiene caracteres no ASCII (acentos), Gradle `TestWorker` puede fallar en el classloader de Windows. En ese caso, compilar las pruebas con `.\gradlew.bat compileDebugUnitTestJavaWithJavac --no-daemon` y ejecutar `org.junit.runner.JUnitCore com.rodrix.musiccreator.PlaybackLogicTest` directamente con el classpath compilado.

## Verificación del APK

```bash
aapt2 dump badging app/build/outputs/apk/debug/app-debug.apk
apksigner verify --verbose --print-certs app/build/outputs/apk/debug/app-debug.apk
```

## Notas de firma y actualización

- `versionName`: `2.1.0` (`versionCode`: `3`).
- Conserva la misma firma de desarrollo que la versión `2.0.0` (`versionCode 2`) para permitir actualización directa sobre instalaciones existentes sin desinstalar.
- Nunca commitear `local.properties`, keystores (`.jks`/`.keystore`), tokens ni cookies.
