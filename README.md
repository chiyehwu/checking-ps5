# PS5 Slim / PS5 Pro / PS5 GTA 6 手把 跨平台庫存監控機器人

支援 **GitHub Actions 24 小時雲端免開機監控**（每 5 分鐘啟動、每 30 秒高頻掃描）與 **Windows 本機免安裝 PowerShell 背景監控**，一有補貨、開放預購或降價立即透過 **Telegram Bot** 推播通知。

## 監控目標與平台

- **商品目標**：PS5 Slim（光碟版 / 數位版）、PS5 Pro、PS5 DualSense《GTA 6》限量版手把（黑 / 白）
- **支援平台**：
  - **Sony Store 台灣官網**：官方分類頁 + 直連商品頁（即時狀態）
  - **宏碁遊戲官網**：直連商品頁讀取精準庫存數 `data-qty` + 分類頁探索新上架（**免登入即可監控**；亦支援選填 `ACERGAMING_COOKIE`）
  - **巴哈姆特商城**：官方商品直連頁 + 關鍵字探索
  - **PChome 24h**：`v4.3` 搜尋 API + `ecapi-cdn` 庫存按鈕 API（精準取得 `Qty` 與 `ForSale`/`PreOrder` 狀態，自動濾除配件與綁片大禮包）
  - **momo 購物網 / 普雷伊**：支援在 `config.json` 填入商品直連網址，並內建 WAF / 403 防誤判偵測（被擋時誠實顯示 `[受防護/略過]`，不會誤判成缺貨）

---

## 第一步：取得 Telegram Bot Token 與 Chat ID（約 3 分鐘）

1. 在 Telegram 搜尋 **`@BotFather`**，輸入 `/newbot` 建立一個機器人，取得 **`TELEGRAM_BOT_TOKEN`**。
2. 點進你剛建立的機器人聊天室，按下 **Start（開始）** 並隨便傳一句話。
3. 在 Telegram 搜尋 **`@userinfobot`** 並按 Start，即可取得你的數字 **`TELEGRAM_CHAT_ID`**。

---

## 第二步：開啟「GitHub Actions 雲端 24 小時免開機」監控（推薦，與截圖相同）

1. 在 [GitHub](https://github.com/new) 建立一個新的 Repository（例如 `checking-ps5`，設 Public 享免費無限執行時數，或 Private 每月免費 2,000 分鐘）。
2. 將本資料夾所有檔案上傳到該 Repository（**不要上傳 `.env`**，`.gitignore` 已幫你自動忽略）。
3. 進入該 Repository 的 **Settings → Secrets and variables → Actions → New repository secret**，新增兩組機密：
   - `TELEGRAM_BOT_TOKEN`：貼上你的 Bot Token
   - `TELEGRAM_CHAT_ID`：貼上你的 Chat ID
   - （可選）`ACERGAMING_COOKIE`：一般商品免填即可監控
4. 點進上方 **Actions** 分頁 → 選擇 **PS5 & GTA6 Controller Stock Monitor** → 按 **Run workflow**（可勾選 `test_notify` 立即收到測試推播！）。
5. **（強烈建議）解決 GitHub 內建 `schedule` 延遲／漏觸發問題**：GitHub Actions 免費內建排程對高頻 cron 經常延遲數小時，建議改用免費的 [cron-job.org](https://cron-job.org/) 每 5 分鐘呼叫 GitHub `workflow_dispatch` API（不會被 `schedule` 限流）：
   - 在 GitHub 建立一組 **Fine-grained Personal Access Token**（只勾選此 Repo，Repository permissions → **Actions: Read and write**）。
   - 在 `cron-job.org` 新增排程（每 5 分鐘一次）：
     - **URL**：`https://api.github.com/repos/chiyehwu/checking-ps5/actions/workflows/monitor.yml/dispatches`
     - **Request method**：`POST`
     - **Headers**：
       - `Authorization`: `Bearer <你的_PAT>`
       - `Accept`: `application/vnd.github+json`
       - `X-GitHub-Api-Version`: `2022-11-28`
       - `Content-Type`: `application/json`
     - **Body**：`{"ref":"main","inputs":{"rounds":"8","max_seconds":"260"}}`
   - 這樣就能穩定每 5 分鐘啟動、每 30 秒掃描，並在每小時準時收到 Telegram 報平安！

---

## 第三步：Windows 本機免安裝立即執行（不需安裝 Python）

1. 複製 `.env.example` 為 `.env`，填入你的 `TELEGRAM_BOT_TOKEN` 與 `TELEGRAM_CHAT_ID`。
2. 在 PowerShell 執行：

```powershell
# 單次巡檢並發一則 Telegram 測試通知
powershell -ExecutionPolicy Bypass -File .\monitor.ps1 -TestNotify

# 本機背景常駐模式（每 30 秒掃描一次）
powershell -ExecutionPolicy Bypass -File .\monitor.ps1 -Daemon -Interval 30
```

若本機有安裝 Python 3，也可直接執行：

```powershell
pip install -r requirements.txt
python monitor.py --daemon --interval 30
```

---

## 自訂設定（`config.json`）

可在 [`config.json`](./config.json) 隨時調整：
- `settings.notify_bundles`：預設 `false`（過濾掉綁片/大禮包，改為 `true` 則連同捆組也通知）
- `settings.max_prices`：各品項價格上限，防止黃牛溢價誤報
- `discovery_scanners.momo_direct_urls.items` / `tvgame_direct_urls.items`：想追加指定 momo 或普雷伊商品頁可直接加在這裡
