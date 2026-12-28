# 名片庫:名片 OCR 辨識資料庫

用手機或電腦拍名片 → 自動辨識成欄位 → 存進名片庫,之後用搜尋框即時找人。整個 App 是一個靜態網頁(原始碼在 `card_scanner/web/`,建置時內嵌成單一檔案 `dist/index.html`),名片資料只存在使用者自己的瀏覽器(IndexedDB),不經過任何伺服器。

## 快速開始

- **直接開**:下載 `dist/index.html`,用 Chrome / Edge / Safari 開啟即可(第一次使用 OCR 需要網路下載辨識引擎)。
- **本機伺服器**:`python -m card_scanner serve`,開 http://127.0.0.1:8780/ ;加 `--host 0.0.0.0` 讓同網段的手機也能開。
- **放到任何靜態網站**(GitHub Pages、公司內網網頁伺服器):把 `dist/index.html` 放上去即可。
- **GitHub Pages**:`.github/workflows/pages.yml` 在 `main` 分支有推送時自動測試、建置並發布(第一次請到 repo 的 Settings → Pages,把 Source 設為「GitHub Actions」)。網址為 `https://<帳號>.github.io/<repo>/`。注意 GitHub Pages 是公開網址,但名片資料存在各自的瀏覽器,不會出現在網站上。
- 修改 `card_scanner/web/` 後執行 `python -m card_scanner build` 重新產生 `dist/index.html`(測試會檢查它是否為最新)。

## 畫面:電腦版與手機版自動切換

依螢幕寬度自動切換(900 px 以上為電腦版),也可在「⋯ → 設定 → 版面」固定為其中一種;切換時正在編輯的內容會保留。

- **電腦版**:左邊是名片清單與快速索引,右邊顯示名片內容。點名片或用 ↑↓ 鍵查看,Enter 編輯,Esc 關閉。「掃描名片」可一次選多張照片,也可把照片拖進視窗或 Ctrl+V 貼上。
- **手機版**:單欄的聯絡人清單、可左右滑動的分組與標籤列,底部有大顆的「掃描名片」按鈕,直接開啟相機取景;編輯畫面是全螢幕,儲存鈕固定在下方,輸入框用 16 px 字避免 iOS 自動放大。
- **相機取景**(需要 HTTPS 或 localhost,GitHub Pages 即可):畫面上有名片框,按快門只裁下框內的高解析影像;可切換直式名片、開補光燈(支援的手機)、「連拍」一次拍多張後按「完成」批次建檔。沒有相機權限或不支援時,可改從相簿選照片。

## Android App

`android/` 把同一份網頁包成 APK(Android 8 以上),辨識引擎與模型都在 App 裡,**不需要網路**。比網頁版多了:開啟手機的「新增聯絡人」並填好資料、系統存檔視窗、返回鍵、相機權限。

```bash
apt install aapt apksigner zipalign dalvik-exchange      # 另需 JDK 11+、python3、curl;不需要 Android Studio
KEYSTORE=金鑰.jks KEYSTORE_PASS=密碼 ./android/build.sh    # → android/build/card-library-<版本>.apk
./android/test/run.sh                                    # 原生程式測試(Robolectric,需要 Maven)
```

- **簽章金鑰要自己保管,不要 commit**:新版必須用同一把金鑰簽,手機才能直接更新;換金鑰就得先解除安裝,名片會一起刪除。發新版時把 `build.sh` 的 `VERSION_CODE` 加 1。
- App 與瀏覽器版的資料各自獨立,用「完整備份 / 匯入」搬移。App 關閉了系統雲端備份(名片是個人資料),換手機前請先匯出。

## 功能

- **掃描**:手機用相機拍或從相簿選(可一次多張),電腦也可拖放或貼上照片。單張辨識完直接進核對畫面;多張先全部存入,再用「儲存,看下一張」逐張核對。
- **看內容像通訊錄**:點名片先看到姓名、公司與「撥打 / 寄信 / 地圖 / 網站 / 加入通訊錄」大按鈕,點任何一項就複製;要改才按「編輯」。刪除不跳確認,改為 8 秒內可「復原」。
- **對著照片核對**(`review.js`):照片上標出讀到的每一行文字;點欄位時標出它在照片上的位置,並在欄位下方顯示該處的放大圖。沒把握的欄位以橘色標示;點照片上的文字(或下方「還有這些文字」)可填入任何欄位。空白欄位收起來,需要時按「+ 傳真」這類按鈕加入。照片太小或模糊會建議重拍。
- **辨識引擎**(「⋯ → 設定」):
  - **內建辨識(預設)**:[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) PP-OCRv5 mobile 官方 ONNX 模型,以 onnxruntime-web 在瀏覽器內執行(`paddle.js`),照片不離開裝置、免費,一個模型支援繁中、簡中、英文、日文。第一次使用從 jsdelivr 與 Hugging Face 下載約 33 MB,之後存在瀏覽器快取;版本以 commit 釘死。流程:
    1. 偵測所有文字行,由文字行決定方向(0/90/180/270)、傾斜與名片範圍;不靠背景顏色,所以陰影、深色名片、雜亂桌面都可以。
    2. 裁出名片後以較高解析度再偵測一次,逐行轉正後辨識,同時得到每行的位置、字高與可信度。
    3. 繁體名片裡偶爾讀成簡體字形的字換回繁體(`hant.js`,對照表取自 OpenCC;后、里、范等本來就正確的字不動)。
    4. `parser.js` 判斷欄位;姓名除了姓氏與字數,也參考字的大小(姓名通常印最大)。
  - **Claude 視覺辨識**:適合手寫、藝術字。照片傳到 Anthropic API(預設 `claude-opus-5-5`),需要自己的 API 金鑰,金鑰只存在這台裝置;請建立專用金鑰並設定花費上限。
  - **進階**:MiniCPM-OCR 自架伺服器(見下方)、Tesseract(舊版引擎,準確度較低;韓文可用)。任何引擎失敗都會自動退回內建辨識,內建辨識載入失敗則退回 Tesseract。
- **快速索引**:
  - 搜尋框即時搜尋(按 `/` 聚焦,方向鍵選擇、Enter 開啟):記憶體內倒排索引,中文以單字 / 雙字索引、英文以字首索引、電話以所有 3 碼以上的數字片段索引,所以「大明」「積體」「thin」、電話末四碼「5678」都能找到;結果依命中欄位加權排序(姓名 > 公司 > 標籤 > Email / 電話 > 職稱 …),命中處以螢光標示,也會露出命中的地址、備註等欄位。
  - 進階語法:`公司:鑫科`、`company:acme`、`#客戶`(標籤)、`電話:5678`、`職稱:經理`、`-離職`(排除)、`"sales manager"`(片語);多個條件以空白分隔表示同時符合。
  - 分組瀏覽:依姓名首字(英文依字母,中文依筆畫)、公司、標籤、建檔月份分組,右側索引列可點選或上下拖曳快速跳到該組;標籤、星號、待確認可疊加篩選。
- **重複偵測**:新增時若 Email、手機或「姓名 + 公司」與既有名片相同,會詢問是否合併(新資料覆蓋、電話與 Email 累加、舊職稱 / 舊公司記入備註)。
- **轉檔**:匯出 Excel 可開的 CSV(UTF-8 BOM)、vCard(.vcf,可匯入手機通訊錄 / Outlook / Google 聯絡人)、完整備份 JSON(含名片照片);可匯入 JSON 備份、CSV(本程式或 Outlook / Google 匯出的欄位名稱)與 vCard。有搜尋或篩選時只匯出目前的結果。單張名片可下載 vCard,並有撥號、寄信、地圖、網站捷徑。

## MiniCPM-OCR 伺服器

模型無法在瀏覽器裡執行,需要一台電腦跑辨識伺服器(以下摘自[官方部署文件](https://github.com/OpenBMB/MiniCPM-OCR/tree/main/docs),埠號沿用官方的 18499):

1. **下載模型**(Hugging Face `openbmb/MiniCPM-OCR-1.0-gguf`):`MiniCPM-OCR-1_0-Q8_0.gguf`(約 0.8 GB)與視覺投影檔 `mmproj-model-f16-4x.gguf`(約 0.9 GB,讀圖必需)。另有 Q4/Q5/Q6 等較小的量化版本可選。
2. **啟動伺服器**,擇一:
   - **llama.cpp**(官方驗證版本 `b11901`,可純 CPU):
     ```bash
     llama-server --model MiniCPM-OCR-1_0-Q8_0.gguf --mmproj mmproj-model-f16-4x.gguf \
       --ctx-size 8192 --parallel 1 --host 127.0.0.1 --port 18499 --alias minicpm-ocr --jinja --reasoning off
     ```
     有 NVIDIA GPU 時加 `--n-gpu-layers 99`(編譯時加 `-DGGML_CUDA=ON`);純 CPU 加 `--n-gpu-layers 0 --no-mmproj-offload`。官方另有 DSpark 推測解碼的草稿模型可加速,參數見官方文件。
   - **Ollama**(v0.40.12 以上):依官方 `ollama_deploy.md` 用 Modelfile 建立名為 `minicpm-ocr` 的本機模型,`OLLAMA_HOST=127.0.0.1:18499 ollama serve`。
   - **vLLM**(NVIDIA GPU):`vllm serve openbmb/MiniCPM-OCR-1.0 --served-model-name minicpm-ocr --port 18499 --trust-request-mm-kwargs --default-chat-template-kwargs '{"enable_thinking":false}'`(完整參數見官方 `vllm_deploy_en.md`);也有官方 Docker 映像 `openbmbofficial/minicpm-ocr`。
3. **連接名片庫**,擇一:
   - **建議:同源代理**。`python -m card_scanner serve --ocr-backend http://127.0.0.1:18499`,開 http://127.0.0.1:8780/ ,App 會自動偵測並改用 MiniCPM-OCR(設定裡的伺服器網址為 `/minicpm`)。瀏覽器不必處理跨來源,後端需要金鑰時用 `--ocr-api-key`,金鑰只留在伺服器。加 `--host 0.0.0.0` 讓同網段的手機也能用電腦上的模型(此時區網內任何人都能使用這個辨識伺服器;手機在 http 網址下無法開相機取景,改用「從相簿選照片」或手機內建相機拍照)。
   - **直接連線**:在 GitHub Pages 版的設定填 `http://127.0.0.1:18499`,按「測試連線」。伺服器必須允許跨來源請求(Ollama 設 `OLLAMA_ORIGINS=https://<帳號>.github.io`;vLLM 用 `--allowed-origins`);從 https 網頁連 http://127.0.0.1 在 Chrome / Edge 可行(可能會先詢問是否允許存取區域網路),Safari 會擋。測試連線失敗時改用上面的同源代理。
4. **量測效果**:`tools/ocr-bench` 可比較各引擎。

注意:官方文件標示支援中文與英文,沒有特別說明繁體中文;MiniCPM-OCR 本身不判斷照片方向:結果的主要欄位少於 2 個時,App 會自動改試 180°/90°/270° 再送一次(多花一到三次辨識時間),也可用編輯畫面的「旋轉」後按「重新辨識」。

## 使用提示

第一次開啟可在空白頁按「載入示範名片」看看效果(8 張虛構名片,可在設定中清除)。手機上可用瀏覽器的「加入主畫面」當成 App 使用。

## 注意事項

- 資料存在瀏覽器裡:換裝置、換瀏覽器看不到,清除瀏覽資料會一併刪除。請定期「⋯ → 完整備份」,並可在設定按「要求永久保存」降低瀏覽器自動清理的機會。名片含個人資料,備份檔請妥善保管,不要 commit 到 repo(repo 與網站都是公開的)。
- 辨識率基準(`tools/ocr-bench/`,虛構名片 × 8 種拍攝狀況):規則定案後才出題的 8 張驗收名片,欄位正確率 83.8%,舊的 Tesseract 引擎為 48.1%。又小又模糊的照片仍不可靠(約 4 成),請靠近名片拍。合成名片不等於真實照片,存檔前請核對。
- 第一次辨識需要能連到 cdn.jsdelivr.net 與 huggingface.co(Claude 另需 api.anthropic.com)。
- 名片備份檔含個人資料,`.gitignore` 已排除預設的匯出檔名,請勿 commit。
- 測試:`pip install -r requirements-dev.txt && pytest`(含 `tests/js/card_scanner.test.cjs` 的解析、搜尋、影像處理單元測試,需要 Node.js);push 到 `main` 時 GitHub Actions 會先測試再發布。辨識率基準測試見 `tools/ocr-bench/README.md`。
