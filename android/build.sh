#!/usr/bin/env bash
# 建置 Android APK(不需要 Android Studio)。
# 需要:JDK 11+、python3、curl、unzip,以及 apt install aapt apksigner zipalign dalvik-exchange
# 簽章金鑰:KEYSTORE(檔案)與 KEYSTORE_PASS(密碼)。同一把金鑰簽的新版才能直接更新舊版;金鑰不要放進 repo。
set -euo pipefail
cd "$(dirname "$0")"
: "${KEYSTORE:?請設定 KEYSTORE}" "${KEYSTORE_PASS:?請設定 KEYSTORE_PASS}"
VERSION_CODE=1 VERSION_NAME=2.0.0
CACHE=${CACHE:-build/cache} OUT=build/out; rm -rf "$OUT"; mkdir -p "$CACHE" "$OUT/assets/www/engine" "$OUT/classes" "$OUT/gen"
get() { # 網址 檔名 sha256
  [ -f "$CACHE/$2" ] || curl -sfL --retry 3 -o "$CACHE/$2" "$1"
  echo "$3  $CACHE/$2" | sha256sum -c --quiet
}
HF=https://huggingface.co/PaddlePaddle ORT=1.23.2
get $HF/PP-OCRv5_mobile_det_onnx/resolve/e6f4fa85f00e168c862bc462aebca69eef9b3d3d/inference.onnx det.onnx a431985659dc921974177a95adcfbb90fd9e51989a5e04d70d0b75f597b6e61d
get $HF/PP-OCRv5_mobile_rec_onnx/resolve/ed152b8b495f84de93cda5709d768548a9127622/inference.onnx rec.onnx da72dc72ca4dc220df0dfde68c1dedc31c58d3e76a25871122e5056227d50092
if [ ! -f "$CACHE/ort-$ORT.tgz" ]; then curl -sfL --retry 3 -o "$CACHE/ort-$ORT.tgz" https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-$ORT.tgz; fi
tar -xzf "$CACHE/ort-$ORT.tgz" -C "$OUT/assets/www/engine" --strip-components=2 package/dist/ort.wasm.min.js package/dist/ort-wasm-simd-threaded.mjs package/dist/ort-wasm-simd-threaded.wasm
(cd "$OUT/assets/www/engine" && sha256sum -c --quiet <<SUM
c6bc9f8e1d0ecc3983a57910e6a30b2230a512bcd2e0207cd64306459c3de7b4  ort.wasm.min.js
90a557d15c02bac4504d95b67f431d8594635ed2a0a62a7f2cd83d090ff91d3e  ort-wasm-simd-threaded.mjs
45eaee27761ad883742a8d4b8fce1538d60ce43b51adf1726fafccc59b8c1a15  ort-wasm-simd-threaded.wasm
SUM
)
cp "$CACHE"/det.onnx "$CACHE"/rec.onnx "$OUT/assets/www/engine/"
# Android 14 framework(編譯與資源連結用,不會包進 APK)
SDK="$CACHE/android-all.jar"
[ -f "$SDK" ] || curl -sfL --retry 3 -o "$SDK" https://repo.maven.apache.org/maven2/org/robolectric/android-all/14-robolectric-10818077/android-all-14-robolectric-10818077.jar

(cd .. && python3 -m card_scanner build -o "android/$OUT/assets/www")
aapt package -f -m -J "$OUT/gen" -M AndroidManifest.xml -S res -I "$SDK" -A "$OUT/assets" -0 arsc -F "$OUT/app.unaligned.apk" \
  --min-sdk-version 26 --target-sdk-version 34 --version-code $VERSION_CODE --version-name $VERSION_NAME
javac -nowarn -encoding UTF-8 --release 8 -cp "$SDK" -d "$OUT/classes" $(find src "$OUT/gen" -name '*.java') 2>&1 | grep -vE "^(Picked up|warning|Note|[0-9]+ warning)" || true
[ -f "$OUT/classes/io/github/frk618shipit/cards/MainActivity.class" ]
dalvik-exchange --dex --min-sdk-version=26 --output="$OUT/classes.dex" "$OUT/classes" 2>&1 | grep -v "^Picked up" || true
(cd "$OUT" && aapt add app.unaligned.apk classes.dex >/dev/null)
zipalign -f 4 "$OUT/app.unaligned.apk" "$OUT/app.aligned.apk"
apksigner sign --ks "$KEYSTORE" --ks-pass env:KEYSTORE_PASS --min-sdk-version 26 --out "build/card-library-$VERSION_NAME.apk" "$OUT/app.aligned.apk"
ls -la "build/card-library-$VERSION_NAME.apk"
