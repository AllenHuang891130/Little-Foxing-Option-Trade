# Little Foxing 每日快照試驗分支
基準 main 29bd0702a2a525883bff478f9d17b37831c72ead。僅供測試，缺少歷史回補及正式環境驗收。
此分支已包含修復差異。測試資料在私人試驗包的 evidence 目錄。原 requirements.txt 不變。
執行 pip install -r backend/requirements.txt httpx 後，以 python backend/check_snapshot.py ../evidence/20261224 ../evidence/20261231 離線驗證。本次測試隔離快取並禁用 requests。connectivity、source_data_audit、local_regression 為前次基準紀錄，新結果見 replay.log。不要把 evidence 推到公開 repo。
python backend/sync_snapshot.py 僅下載至新暫存目錄。手動 Actions 同樣不發布。官方 DailyMarketReportOpt 的 Close 轉為 Last，DailyMarketReportFut 沿用原映射，法人沿用原 16 欄轉換。依報表 Date 命名，法人和行情獨立入庫。收盤後首份通過檢查的檔案會保留，後續不修訂。到期日期缺少時沿用 V4 估算，遇假日須核對。未包含逐筆成交與 POC。無法保證早上已有當夜資料。
先在測試 repo 預設分支使用獨立 Supabase 專案，建立私有 taifex-cache，設定 Actions secrets SUPABASE_URL、SUPABASE_SECRET_KEY。確認日期、完整性與到期日後設 Actions variable LF_SYNC_ENABLED=true。台北 07:00 僅夜盤，16:00、19:30、22:00 全部，實際時間可能延遲。先不要接正式庫。
Render 測試服務 root backend，pip install -r requirements.txt，uvicorn server:app --host 0.0.0.0 --port $PORT，沿用原環境但換成測試庫密鑰。測試 force=false。force=true 仍可能遇到歷史下載 403。
回滾先停用 workflow，還原前一版 Render 部署與環境，撤回分支修改。已新增的物件不會自動消失，按紀錄隔離有疑義的新檔，保留原快取。

## 隔離測試 Load Dates
僅在測試環境設定 LF_SNAPSHOT_TRIAL=1，無需開啟排程。請使用空白 TAIFEX_DATA_DIR 和空白 Supabase 環境變數，或獨立測試庫。正常讀取依序為本地、雲端、官方每日報表。測試模式跳過歷史表單，缺少日期會回報錯誤。Force 略過快取，只能取得官方快照當天，雲端同名檔案不覆蓋。停用時移除變數。
安裝 httpx 後執行 python backend/check_live.py YYYY-MM-DD，填入官方報表日。此測試使用臨時空目錄，會查詢日夜盤、Gamma 及法人。固定反例 2025-12-31 預期為缺少的舊日期。
2027-01-02 隔離環境實測報表日期 2026-12-31，日盤 2816 筆、夜盤 2780 筆、法人 6 筆。日夜盤及 Gamma 查詢四個端點成功。尚未驗證正式部署。不要將兩日快照視為完整法人歷史。

## Render 隔離驗收未通過（2027-01-02）
修復分支 204ebfa，Oregon Free，Python 3.14.10，空快取，無 Supabase。建置成功後在 Render 執行 python -u check_live.py 2026-12-31。20:12:47 台北時間，GET https://openapi.taifex.com.tw/v1/DailyMarketReportOpt 回應 HTTP 403，FastAPI TestClient POST /expiries 回應 422，測試停止。後續期貨、法人及 Gamma 未執行。未取得回應標頭與本文，不能斷定 Cloudflare 挑戰或 IP 封鎖。測試服務已暫停。正式服務未更新。暫勿合併或啟用排程，須確認官方允許的歷史介接方式及 Render 可用性。

## Load Dates 缺檔測試（未部署）
僅測試時同時設定 LF_SNAPSHOT_TRIAL=1、LF_HISTORY_TRIAL=1。超過七個日曆日的日期直接使用原歷史下載器。近七天先查官方快照，早於快照日期才轉歷史。七天只用於選擇來源，不代表支援七天回查。遇拒絕不轉其他來源。
執行 python backend/check_load_dates.py 2026-12-31 會隔離本地目錄並清除測試程序的雲端設定。2027-01-02 本地真實 API 傳回 2816 筆、9 個到期選項，斷網重讀一致。2026-10-16 原歷史流程在 GET 表單已被拒絕 (403)，未能送出日期。新增分流後以模擬 403 確認只請求一次且不寫檔。未證實任意歷史回補，正式站與 Supabase 未變動。

## 隨選查詢測試 2027-01-02
僅針對手動 Load Dates，無排程。每個工作程序內相同日期依序查快取，試驗模式保留最近一組同日選擇權與期貨原始報表 60 秒供日夜盤共用。Force 重新抓取。HTTP 403 後同一來源暫停 300 秒，包括 Force。
- python backend/check_concurrent_load.py 2026-12-31：空快取實際連線，兩次 Single 及一次 Day vs Night，均 200，總計一次 opt 和一次 fut。須使用官方最新報表日期。
- python backend/check_load_denial.py：離線模擬 403，只確認拒絕後不重試、不寫檔。
- 官方 dlOptDailyMarketView 實際 GET 回傳 HTTP 403、CF-Mitigated challenge。官方 swagger.json 回傳 200，行情端點未宣告日期參數。未取得 2026-10-16 歷史資料，仍不符合上線條件。
