# PS5 & GTA 6 手把跨平台庫存監控專案 — 交接記憶與規則

> 本文件供 Windows / Mac / Cloud (☁️) Antigravity 跨裝置無縫接手使用，不包含任何機密或 Token。

## 1. 專案目標與使用者偏好
- **監控商品**：
  1. PS5 Slim 光碟版（`CFI-2118A01`）
  2. PS5 Slim 數位版（`CFI-2118B01`）
  3. PS5 Pro 主機
  4. PS5 DualSense《Grand Theft Auto VI (GTA 6)》限量版無線控制器（黑 / 白）
- **推播條件（已與使用者確認）**：
  - 推播管道：**Telegram Bot**（GitHub Actions Secrets 已設定 `TELEGRAM_BOT_TOKEN` 與 `TELEGRAM_CHAT_ID`）
  - **僅通知有現貨可直接購買**（`notify_on_preorder: false`，已明確關閉預購通知）
  - **排除綁片／同捆大禮包與副廠配件**（`notify_bundles: false`）
  - **價格上限（防黃牛，已調高以納入宏碁遊戲售價）**：
    - `ps5_slim_disc`: ≤ NT$23,000
    - `ps5_slim_digital`: ≤ NT$21,000
    - `ps5_pro`: ≤ NT$29,500
    - `gta6_controller`: ≤ NT$3,200
  - **每 6 小時報平安（Heartbeat）**：`heartbeat_interval_minutes: 360`（透過 `state.json` 的 `_meta.last_heartbeat_ts` 搭配 GitHub Actions cache 控管；若有符合條件的現貨會立刻單獨推播，不需等報平安時間）
  - **訊息格式要求**：每則通知都必須明確標示**平台名稱、商品名稱、價格、庫存數與直達購買網址**。

## 2. 六大平台實測狀態
1. **Sony Store 台灣官網** — ✅ 正常：`https://store.sony.com.tw/category/list/ps-main-acc` + 4 支直連頁（PS5 Slim 光碟/數位、GTA 6 白/黑手把）。
2. **宏碁遊戲（Acer Gaming）** — ✅ 正常：登入頁有圖片驗證碼（不嘗試破解），但商品詳情頁 `<main data-qty="0">` **免登入即可直接讀取即時庫存數**與 JSON-LD 價格。
3. **巴哈姆特商城** — ✅ 正常：3 支直連頁（PS5 Pro `sn=37915`、Slim 光碟 `sn=40529`、Slim 數位 `sn=40530`）+ 關鍵字探索，解析 JSON-LD `"price"` 與 `NT 27680 元`。
4. **PChome 24h** — ✅ 正常：`v4.3` 搜尋 API + `ecapi-cdn` 庫存按鈕 API 讀取精準 `Qty` 與 `ButtonType`（含官方原價 NT$2,702 的 GTA 6 黑/白手把）。
5. **普雷伊（tvgame.com.tw）** — ✅ 正常：3 支直連頁（Slim 光碟 `11359500`、Slim 數位 `11359504`、PS5 Pro `10306716`），解析 `window.ServerRenderData["SalePageIndexViewModel"]` 內的精準庫存 **`SellingQty`**（不可誤信 91APP 固定寫死的 `schema.org/InStock`）。
6. **momo 購物網** — ⚠️ 已掛入 4 支直連頁（`14881502`、`14882040`、`15680084`、`TP00090920000126`），但 momo Akamai 防火牆會對非瀏覽器請求回傳 HTTP 403；程式會誠實顯示 `[受防護/略過]`，**切勿誤判成 `[缺貨]`**。

## 3. 雲端部署與目前待完成事項
- **GitHub Public 儲存庫**：`https://github.com/chiyehwu/checking-ps5`（Public 享無限免費 GitHub Actions 時數）。
- **核心檔案**：
  - `monitor.py`：GitHub Actions 雲端（Ubuntu + Python 3.12）主程式
  - `monitor.ps1`：Windows 本機零相依 PowerShell 版
  - `config.json`：商品網址、價格上限、排除／綁片字詞與報平安設定
  - `.github/workflows/monitor.yml`：GitHub Actions 工作流（`workflow_dispatch` 實測每次 35 秒內成功且 Telegram 推播正常）
- **目前待處理（排程觸發）**：
  - 由於 `.github/workflows/monitor.yml` 最初是透過 GitHub REST API 建立，GitHub 內建 `schedule` 排程尚未自動觸發過。
  - 解法二選一（使用者已開到 GitHub Fine-grained PAT 建立頁準備設定）：
    1. 在 GitHub 網頁版直接編輯並 Commit 一次 `.github/workflows/monitor.yml` 喚醒內建排程；或
    2. 透過免費的 `cron-job.org` 每 5 分鐘 `POST https://api.github.com/repos/chiyehwu/checking-ps5/actions/workflows/monitor.yml/dispatches`，Body 為 `{"ref":"main","inputs":{"rounds":"8"}}`（需 Fine-grained PAT 的 `Actions: Read and write` 權限）。
