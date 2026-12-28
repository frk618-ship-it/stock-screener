# 辨識率基準測試

24 張虛構名片(`cards.cjs`:黑體、明體、楷體、細字、深色底、色塊、中英日文)× 8 種拍攝狀況(正放、桌上歪斜、透視斜拍、陰影、轉 90°、倒置、又小又糊、昏暗有雜訊),走 App 實際的前處理、辨識與欄位判斷,計算欄位正確率(整個欄位完全一致才算對)。

```bash
cd tools/ocr-bench
npm i playwright onnxruntime-web@1.23.2 tesseract.js@7.0.0 @tesseract.js-data/chi_tra@1.0.0
npx playwright install chromium          # 另需字型:fonts-noto-cjk fonts-noto-cjk-extra fonts-arphic-ukai fonts-arphic-uming
for m in PP-OCRv5_mobile_det PP-OCRv5_mobile_rec; do
  mkdir -p models/$m && curl -L -o models/$m/inference.onnx https://huggingface.co/PaddlePaddle/${m}_onnx/resolve/main/inference.onnx
done
(cd ../.. && python -m card_scanner build)
node bench.cjs --engine paddle --set final -v     # --engine paddle,tesseract  --set dev|holdout|final|all  --conds clean,tilt
```

## 2026-12 結果

| 名片組 | PaddleOCR | Tesseract(舊) |
|---|---|---|
| dev(調整用) | 92.8% | 52.3% |
| **final 首次執行(規則定案後才出題)** | **83.8%** | **48.1%** |

- `final` 首次執行後,依錯誤補了通則(更多網域、「廠址」、「分機」、姓氏「姜」),之後除「又小又糊」以外的狀況約 95%;這個數字已看過答案,**不能當作驗收結果**。要再驗收請新增一組名片。
- 「又小又糊」約 4 成,是原圖資訊不足;App 會偵測並提醒重拍。
- 合成名片不等於真實照片,數字用來比較版本之間的差異。
- PP-OCRv5 server 辨識模型(81 MB)在瀏覽器分頁會記憶體不足,未採用。
