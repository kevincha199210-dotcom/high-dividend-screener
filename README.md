# 纯高股息基本面 · 每日收盘选股看板（双模可托管版）

严格还原最原始策略规则的每日收盘选股工具，同时支持**静态托管（零成本自动每日更新）**、**Docker/云服务托管（保留网页端立即刷新）**和**本地运行**。

## 策略规则（原版参数未改动）
- 股票池：沪深 A 股，剔除科创（`68*`）、北交（`4*`/`8*`/`92*`）、B 股（`20*`/`90*`）、ST/`*`/`退`、停牌及涨跌停股票
- 3 年累计股息率：**前 10%**（近 `365 * 3` 天股权登记日分红 ÷ 总市值）
- 估值成长：`0.1 < PEG < 2`
- 业绩筛选：单季营收同比 `> 3%`、单季净利同比 `> 8%`、单季扣非 ROE `> 4.5%`
- 目标持仓：前 **5** 只（默认按聚宽代码升序显示，支持一键切换按 3 年股息率降序）

## 方案 A：GitHub Pages + GitHub Actions（推荐，零成本全自动）
1. 在 GitHub 新建一个仓库（公开仓库免费额度充足），将本项目推送到 `main` 分支：
   ```bash
   git init
   git add .
   git commit -m "init high dividend screener"
   git branch -M main
   git remote add origin https://github.com/<你的用户名>/<仓库名>.git
   git push -u origin main
   ```
2. 进入仓库 **Settings → Pages → Build and deployment → Source**，选择 **GitHub Actions**。
3. 内置工作流 [`.github/workflows/daily-screen.yml`](.github/workflows/daily-screen.yml) 会：
   - 每个工作日 **北京时间 15:10**（`cron: '10 7 * * 1-5'`）自动运行 `python screener.py`
   - 自动将更新后的 `public/data/` 提交回仓库并发布 `public/` 到 GitHub Pages
   - 也支持在 **Actions** 页面点击 **Run workflow** 手动触发
4. 网页会自动识别为**托管静态模式**，使用相对路径加载 `./data/manifest.json`、`./data/latest.json` 与 `./data/history/YYYY-MM-DD.json`，完美兼容子路径访问。

> 提示：GitHub Actions 位于海外机房，极少数情况下国内财经接口可能偶发超时或限流；若遇失败可在 Actions 页面重试或改用方案 C。

## 方案 B：Netlify / Cloudflare Pages（绑定同一仓库）
- 已内置 `netlify.toml`，将 **Publish directory** 设为 `public`，无需构建命令（留空）。
- 只要方案 A 的 GitHub Actions 每日把更新后的 `public/data/` 提交回仓库，Netlify / Cloudflare Pages 就会自动同步上线。

## 方案 C：Docker / Zeabur / Render / VPS（保留“立即刷新”按钮）
```bash
docker build -t high-dividend-screener .
docker run -d -p 8765:8765 --name screener high-dividend-screener
```
- `server.py` 自动读取环境变量 `PORT`（若设置 `PORT`，默认监听 `0.0.0.0`）和 `HOST`。
- 容器内内置 `15:05` 自动刷新线程（已配置 `TZ=Asia/Shanghai`），网页端保留**立即刷新**按钮和实时进度条。

## 本地运行
直接双击 `start.bat`，自动启动 `python server.py` 并打开 `http://127.0.0.1:8765`（每个工作日 `15:05` 自动更新）。
