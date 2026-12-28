#!/usr/bin/env bash
# 以 Robolectric(JVM 上的真實 Android 14 framework)測試原生程式。先執行 ../build.sh。
set -euo pipefail
cd "$(dirname "$0")"; mkdir -p lib
G=https://dl.google.com/dl/android/maven2/androidx
aar() { [ -f "lib/$2.jar" ] || { curl -sfL -o lib/tmp.aar "$G/$1"; unzip -p lib/tmp.aar classes.jar > "lib/$2.jar"; rm lib/tmp.aar; }; }
aar test/monitor/1.7.2/monitor-1.7.2.aar monitor
aar test/espresso/espresso-idling-resource/3.6.1/espresso-idling-resource-3.6.1.aar idling
aar tracing/tracing/1.1.0/tracing-1.1.0.aar tracing
# 測試固定在 Android 14;Robolectric 另外會找最新版的 jar 當編譯版本,用同一個即可
for v in 14-robolectric-10818077 15-robolectric-12650502; do ln -f ../build/cache/android-all.jar "lib/android-all-$v.jar"; done
mvn -q -B test && sed -n 4p target/surefire-reports/*.txt
