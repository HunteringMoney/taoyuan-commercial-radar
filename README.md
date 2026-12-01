# 桃園商業區土地獵人

手機網頁：[桃園土地雷達](https://hunteringmoney.github.io/taoyuan-commercial-radar/)

## 目前狀態

- ✅ 手機版靜態介面、個人勘查筆記與 Google Maps 定位
- ✅ 僅顯示 `district=桃園區`、`zone=商業區` 且 `official_zoning_verified=true` 的正式候選資料
- ✅ 已串接市府圖台供待查街廓及地籍預查；正式法定分區尚未驗證，因此 `docs/targets.json` 仍是空名單
- ✅ GitHub Pages 已公開手機網址
- ✅ 掃描只在使用者手動執行時啟動；平常開啟網頁不會更新名單

**注意：** 此版本不是已完成的 AI 自動找地系統。個人筆記僅存於目前裝置的瀏覽器，不會跨裝置同步，建議使用匯出備份。請勿輸入地主個資。

[桃園市都市計畫地理資訊服務網](https://urplanning.tycg.gov.tw/gisMap/)

## 手動更新土地雷達

工作流程：[`.github/workflows/notify-verified-targets.yml`](.github/workflows/notify-verified-targets.yml)，已取消每日排程與推送觸發。點選手機網頁的「手動更新土地雷達」，登入具備儲存庫寫入權限的 GitHub 帳號，再點 `Run workflow`、選擇 `main` 並確認。成功部署後重新整理手機頁即可讀取新名單。

通知方式：有首次出現、且完成資料核對及人工審核的目標，才建立一個 GitHub Issue。同一目標 ID 不會重複建立通知。沒有合格目標，不建立 Issue。

**正式法定分區仍未驗證**，`docs/targets.json` 仍為空名單，因此不會製造假的目標。正式輸入須經由官方 GIS 核對桃園區商業區，再填入 `verification_status: official_zoning_verified` 及目標的來源與審核欄位；單靠網站地址文字、OpenStreetMap 商業標籤或自行設定欄位，不等於核對完成。

要收到通知：於 GitHub 儲存庫右上角 **Watch → Custom → Issues**，並在 GitHub 帳號 Notifications 設定啟用 Web / Email 通知。GitHub 手機 App 可顯示支援的推播通知。

目前沒有正式驗證目標；手動更新進度可在 Actions 查看。網路或資料查核失敗時保留上一份成功的待查名單。儲存庫是 Public，Issue 內的地址和分析結果都將公開，勿寫地主個資。
