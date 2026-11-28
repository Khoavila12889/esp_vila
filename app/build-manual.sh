#!/bin/bash
# Build APK Nghe Panel KHONG dung Gradle daemon (moi truong sandbox chan
# giao tiep client<->daemon cua Gradle). Dung thang cong cu SDK:
# aapt2 (resources) -> kotlinc (code) -> d8 (dex) -> zipalign -> apksigner.
# Yeu cau env: NGHE_STORE_PW, NGHE_KEY_PW (mat khau keystore), JAVA_HOME.
set -e
export JAVA_HOME=${JAVA_HOME:-$HOME/jdk17}
export PATH="$JAVA_HOME/bin:$PATH"
SDK=${ANDROID_SDK:-$HOME/android-sdk}
BT=$SDK/build-tools/35.0.1
ANDROID_JAR=$SDK/platforms/android-35/android.jar
KOTLINC=${KOTLINC:-$HOME/kotlinc/bin/kotlinc}
STDLIB=$HOME/kotlinc/lib/kotlin-stdlib.jar
APP=$(cd "$(dirname "$0")/nghepanel" && pwd)
SRC=$APP/src/main
OUT=$APP/build-manual

rm -rf "$OUT" && mkdir -p "$OUT/gen" "$OUT/dex"

echo "[1/5] aapt2 compile + link"
$BT/aapt2 compile --dir "$SRC/res" -o "$OUT/compiled.zip"
$BT/aapt2 link -o "$OUT/app-unsigned.apk" -I "$ANDROID_JAR" \
  --manifest "$SRC/AndroidManifest.xml" "$OUT/compiled.zip" --java "$OUT/gen"

echo "[2/5] kotlinc"
$KOTLINC -classpath "$ANDROID_JAR" -d "$OUT/classes.jar" \
  "$SRC/java/vn/goldenfarm/nghepanel/MainActivity.kt" \
  $(find "$OUT/gen" -name "*.java")

echo "[3/5] d8 dex"
$BT/d8 --release --output "$OUT/dex" --lib "$ANDROID_JAR" \
  "$OUT/classes.jar" "$STDLIB"

echo "[4/5] package + zipalign"
(cd "$OUT/dex" && zip -q ../app-unsigned.apk classes.dex)
$BT/zipalign -f 4 "$OUT/app-unsigned.apk" "$OUT/app-aligned.apk"

echo "[5/5] apksigner sign + verify"
$BT/apksigner sign --ks "$HOME/nghe-panel.jks" \
  --ks-pass env:NGHE_STORE_PW --key-pass env:NGHE_KEY_PW \
  --out "$OUT/NghePanel.apk" "$OUT/app-aligned.apk"
$BT/apksigner verify "$OUT/NghePanel.apk"
$BT/aapt2 dump badging "$OUT/NghePanel.apk" | head -3
ls -la "$OUT/NghePanel.apk"
echo "BUILD_OK: $OUT/NghePanel.apk"
