# Bowen 量化研究与看板

项目包含行情采集、因子计算、回测、模型研究和本地网页。建议使用 Windows 64 位、Python 3.10 x64、Git 和 PowerShell。代码和说明以 UTF-8 保存。

## 第一次拉取

在有仓库读取权限的电脑上执行以下命令。建议使用较短的路径，例如 `C:\work\bowen`。

```powershell
git clone -c core.autocrlf=false --branch main https://github.com/abcryingfish/bowen.git
Set-Location bowen
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

默认依赖包含 Notebook、PyTorch 和强化学习工具，首次下载较大。如果需要使用 GPU，请先在新虚拟环境安装与显卡驱动匹配的 [PyTorch](https://pytorch.org/get-started/locally/)。

在已有的 `main` 工作副本更新时，先用 `git status` 检查本机改动，再执行下列命令。若快进失败，保留本机修改，先核对分支差异。

```powershell
git pull --ff-only origin main
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

## 只启动本机看板

先确认有可写的 `D:\database` 目录。API 启动时会初始化或迁移风格模型账本。首次试运行建议使用独立的数据副本。在项目根目录打开两个 PowerShell 窗口，各执行一条命令。

```powershell
.\.venv\Scripts\python.exe .\可视化\api_server.py --host 127.0.0.1 --port 8000
```

```powershell
.\.venv\Scripts\python.exe .\可视化\web_server.py --bind 127.0.0.1 --port 8086 --no-start-intraday
```

依次打开 [API 健康检查](http://127.0.0.1:8000/api/health) 和 [量化因子看板](http://127.0.0.1:8086/量化因子/index.html)。两个窗口分别按 Ctrl+C 停止。**`可视化\start_all.bat` 还会启动真实交易 GUI 服务**，首次验收只运行上面两条命令。

## 换电脑需要单独准备的内容

| 用途 | 准备工作 |
| --- | --- |
| 查看历史行情、财务和因子 | 从可信备份按原目录恢复 `D:\database`。常用目录包括 `stock_basic_data_daily`、`stock_basic_data_mins`、`qmt_company_data`、`qmt_turnover_data`、`stock_adj_daily`、`index_data_daily` 和 `signal_daily`。仓库附带证券清单和小型测试样本。仅通过健康检查无法验证行情覆盖。 |
| 续算和盘前状态 | 一起恢复对应日期的批准范围 `signal_daily\_state\factor_production_scope.json`、缓存、种子、冻结输入和关联目录。核对目录联接的目标。使用停写快照或数据库自带备份，避免单独复制运行中的数据库主文件。先阅读[日更规范](docs/每日数据更新异常核查与修复规范.md)。 |
| 下载与实盘 | 按券商要求安装 QMT、匹配的 xtquant 和本机登录配置。旧脚本使用的 TA-Lib、厂商 SDK 按需安装。交易 GUI 另需 `mss`、`PyAutoGUI`、`pyperclip`、`rapidocr-onnxruntime` 和 `opencv-python`，详见[实盘说明](实盘环境/README.md)。 |
| 模型研究与知识图谱 | 使用 MLflow 的脚本另装 `mlflow==3.15.1`，按需恢复模型、实验记录、`outputs` 下的板块结果及 Neo4j 数据，并在本机设置认证信息。 |
| 模型详情解锁 | 通过安全渠道把原机器项目根目录的 `.model-password.sha256` 放到新机器项目根目录，再重启 Web 服务。缺少配置时仅模型解锁不可用。不要把该文件放入网页静态目录或提交到 Git。 |

## 离线自检

以下测试使用本地样本和临时目录。前端测试需要 Node.js，主看板静态页面无需 npm 构建。

```powershell
.\.venv\Scripts\python.exe -m pytest -q 可视化/test_web_server.py 可视化/test_factor_library_compare_service.py 工具/test_证券增量索引.py 实盘环境/test_preopen_prior_real_bar_axis.py ZXW因子/test_incremental_frame_merge.py
node --test 可视化/test_intraday_factor_handoff.cjs 可视化/test_intraday_new_signals.cjs
```

更多入口见[项目地图](AGENTS.md)、[看板说明](可视化/README.md)和[回测说明](backtrader/readme.txt)。
