# 海克斯大乱斗助手 v0.3.1

Windows 桌面端，使用 PySide6。**绿色版**解压后双击 `HextechAramHelper.exe`，**源码版**配置环境后双击 `start.bat`。初次体验可进入演练模式，无需启动游戏。程序优先读取已校验的本地统计缓存，缺失或损坏时使用内置 16.24 样本。图标按需在后台下载，缺图时显示名称首字。

**非官方社区项目，仅限个人学习与非商用。** 本助手未经 Riot Games 认可或赞助，文中的观点和建议均不代表 Riot Games。胜率反映历史样本中的相关性，不能证明某件装备或某个海克斯会导致胜负，也不保证本局结果。AramHex 胜率数据采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)。

## 给朋友分享绿色版

1. 将原始 `dist/HextechAramHelper-v0.3.1-win64.zip` 和同名 `.zip.sha256` 发给朋友。不要转发已经运行过的目录，其中可能有个人战绩和配置。
2. 在 Windows x64 上核对校验值，将整个 ZIP 解压到可写目录。进入 `HextechAramHelper` 文件夹，保留 `_internal` 和 `使用说明.txt`，双击 `HextechAramHelper.exe`。无需安装 Python。OCR 依赖系统的 Windows PowerShell 和简体中文识别功能。
3. 首次启动可直接使用内置样本，稍后自动同步完整数据。想全程离线演练时，从解压目录运行 `.\HextechAramHelper.exe --offline --demo --overlay`。迁移时先退出程序，再复制整个目录。

```powershell
$zip = '.\HextechAramHelper-v0.3.1-win64.zip'
(Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -eq ((Get-Content -LiteralPath "$zip.sha256") -split '\s+')[0]
```

比较结果应为 `True`。校验值用于发现文件损坏或内容变化，请通过可信渠道获取原版和校验值。

## 源码安装与运行

已配置好 `.venv` 时可以直接运行。新环境需要 Windows、Python 3.12 或以上版本、Windows PowerShell 及系统的简体中文 OCR 功能。中文识别测试使用微软雅黑或黑体。在项目根目录的 PowerShell 中执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py --demo --overlay
```

`run.py` 直接从项目的 `src` 加载程序。已激活虚拟环境时也可以用 `python run.py`。未激活时推荐使用启动脚本或显式指定虚拟环境解释器。

如果双击后没有出现主窗口，可查看 `logs/startup_error.log` 中的启动异常。若个人战绩库无法打开，助手会保留原文件并停用战绩功能。先退出助手并备份 `data/personal.db` 及同名附属文件，再恢复可用的数据库备份。也可将原文件一并移到备份目录，重启创建新库，再从个人战绩页导入 JSON 备份。

| 操作 | 命令 |
| --- | --- |
| 正常启动，沿用保存的模式 | `.\start.bat` |
| 从选人演练开始 | `.\start.bat --demo` |
| 启动时同时显示置顶浮窗 | `.\start.bat --overlay` |
| 强制使用内置样本，禁用外网同步、联网更新和图标下载 | `.\start.bat --offline` |
| 无游戏、无外网演练 | `.\start.bat --offline --demo --overlay` |
| 仅同步最新常规数据，打印进度后退出 | `.\start.bat --sync-only`，兼容 `--sync` |
| 检查当前数据来源与数量 | `.\start.bat --check` |
| 导出完整缓存 | `.\start.bat --export .\aramhex.json` |
| 从可信本地包导入 | `.\start.bat --import .\aramhex.json` |
| 用本机 16.24 缓存重建样本 | `.\.venv\Scripts\python.exe scripts\build_fallback.py` |
| 运行全套测试，含真实 WinRT 中文识别 | `.\.venv\Scripts\python.exe -m pytest` |

## 实机操作

1. 建议在主显示器上以**无边框窗口化**运行游戏。关闭助手顶部的「演练模式」，客户端进入选人或局内后，助手每约 1.7 秒从本机只读接口获取一次状态。实机模式下即使指定 `--offline` 也会尝试读取本机游戏接口。
2. 默认进游戏时收起主窗口和浮窗。在结算或回到选人时，助手会恢复因开局而隐藏的主窗口。演练模式不触发自动隐藏。在「设置与数据 → 游戏内隐藏与托盘」可分别调整进局隐藏、进局显示浮窗、结算恢复和关闭到托盘。
3. 三张海克斯出现时按 **F8** 截屏识别。主窗口隐藏时，手动识别完成只展开迷你浮窗。推荐按平滑胜率排序，请从左到右核对原卡位。识别不准时可手动补全一至三个名称，或导入本机截图测试。选好后在助手点击「确认已选」，只更新助手记录。
4. 按 **F9** 显示或隐藏置顶浮窗。拖动标题栏移动位置，点击「收起」保留标题小条。浮窗与设置页的透明度滑块实时联动，范围为 30%～100%。
5. 按 **F10** 或点击顶栏「隐藏」可立即隐藏主窗口和浮窗。再次按键恢复之前可见的窗口。真实对局中优先只显示浮窗，需要主窗口时点击浮窗上的「主窗口」或双击托盘图标。
6. 默认点击关闭按钮会把主窗口隐藏到系统托盘，后台监控和热键继续工作。双击托盘图标切换主窗口，右键可切换浮窗、截屏识别、一键隐藏、开关进局自动隐藏或选择「退出程序」。没有可用托盘时主窗口会最小化到任务栏。「设置与数据」也提供「退出程序」按钮。

主窗口默认 980×640，最小 820×540，随屏幕可用区域调整。浮窗宽 304 像素，折叠后约 38 像素高。设置中的三组热键可改为 `Alt+Q`、`Ctrl+Shift+X` 等不同组合。按回车或移出输入框即注册并保存，冲突时保留已注册的原组合。升级时如原有按键占用了 F10，助手会保留原绑定，并为隐藏操作选用空闲的 F9 或 F8，实际组合以底栏和设置页为准。

卡片位置有偏差时，在「海克斯推荐」或「设置与数据」打开校准器。拖动框体平移，拖边或角调整大小。「恢复默认」重置编辑中的三框，按回车保存，按 Esc 放弃。设置页的「恢复默认区域」直接生效。比例以主屏幕为准，导入完整截图也使用这些比例。自动 OCR 默认关闭，开启后在真实对局、助手未获焦且没有待选卡时约每 5.1 秒尝试一次，仅采纳三张均高置信度的结果，主窗口隐藏时保持静默。所有选择都需要手动确认。

彻底退出会关闭浮窗、注销热键并回收 WinRT 识别进程。同步和图标下载在读取分块时检查退出信号，后台任务共用 2.5 秒退出等待时间。助手不注入游戏、不读写游戏进程内存、不模拟按键。截图在本机内存中裁剪，文字识别通过匿名管道交给本机 PowerShell。

## 六个页面与演练

| 页面 | 可执行的操作 |
| --- | --- |
| 选人监控 | 查看当前英雄、技能、核心三件套、热门海克斯、五人阵容短板和候补池建议。演练可切换五法师、五射手、均衡阵容。 |
| 海克斯推荐 | 搜索当前英雄、截图或手动匹配，比较稀有度、梯队、平滑与原始胜率、基准差、样本量、效果与联动装备。已选标签支持撤销或清空。 |
| 局内监控 | 查看双方击杀、十人等级、战绩、装备及复活时间。悬停图标查看名称。根据物理、法术、前排与回复威胁查看下一件核心装和针对装。 |
| 英雄胜率榜 | 按名称、称号、英文名、定位或梯队筛选，点击列头排序。选择英雄查看各稀有度的优选海克斯、成装和技能，再转到三选一。 |
| 个人战绩 | 查看总场次、总胜率、近 20 场胜率、平均 KDA 和个人英雄、海克斯统计。可筛选、补录、编辑海克斯和备注、删除或导入导出 JSON。 |
| 设置与数据 | 调整热键、浮窗和 OCR，设置自动同步、镜像与程序更新源，核对数据时间与样本，导入或导出统计离线包。 |

顶部可切换全体、娱乐、中分和前 5% 分段，胜率榜与推荐随之更新。内置样本保留 173 位英雄名册、238 个海克斯及 39 位英雄的抽样统计。其余英雄显示缺失值，联网同步或导入完整包后即可查询完整统计。技能和海克斯使用所选分段。选人页和胜率榜按 AramHex 原始顺序展示首套核心三件套，优先使用前 5% 分段统计，样本不足时回退到全体。局内优先匹配玩家已经购买的装备。

候补英雄综合分提高且胜率不低于当前英雄时显示「强烈推荐」。综合分提高但该英雄的分段胜率较低时显示「可补短板」。综合分没有提高或缺少可比样本时显示「保持当前」。

打开演练后真实轮询暂停。用左下角「选人 → 海克斯三选一 → 局内混战 → 模拟结算」体验全流程。三选一可指定棱彩、黄金、白银或随机稀有度。局内可切换混合、重法术、重坦、高回复阵容。**模拟结算不会自动写入战绩**，需要在「个人战绩」点「写入模拟战绩」。切回实机即恢复轮询。

实机根据局内和结算信息识别 ARAM、KIWI 等大乱斗模式，缺少模式时参考 [Riot 队列编号](https://static.developer.riotgames.com/docs/lol/queues.json)。识别出 CLASSIC 等其他模式时，界面会提示不自动记录。旧版接口完全不提供模式和队列信息时，仍按原逻辑保存完整结算，可在个人战绩页核对。自动结算按对局 ID 只新增一次，保留已有的手工校正和备注。结算期间增删本局海克斯也会同步到对应战绩。

## 数据同步与镜像加速

在「设置与数据 → 自动同步与数据加速」选择下载源。正常启动约 3 秒后，若正在使用兜底样本、从未同步或达到间隔，助手会在后台同步一次。间隔默认 6 小时，可设为 1～168 小时，在启动时判断。演练模式和 `--offline` 会跳过自动同步与自动检查程序更新。上次成功时间会写入设置，失败时保留现有数据并在状态栏提示。在联网模式下随时可以点「立即同步」。

- **自动回退**依次尝试 GitHub 原始文件、jsDelivr 和 Fastly。清单与每个统计文件分别选择来源。下载超时、状态码异常或哈希不符时切换镜像。若清单含整数 `seq`，两个 CDN 优先使用 `@data-v{seq}` 获取统计文件，404 时再请求 `@main`。
- **指定来源**可锁定某个预设源。「自定义地址」填写包含 `latest.json` 的目录，使用 HTTPS，本机测试也支持 `http://127.0.0.1:端口` 和 `http://localhost:端口`。有效的自定义镜像不可用时再试预设源。请使用可信镜像，清单决定统计文件的校验值。
- 镜像适用于 AramHex 胜率统计。静态资料来自 Data Dragon 和 CommunityDragon。若网络环境受限，可以从有完整缓存的电脑导出统计 JSON，再在另一台电脑导入。个人战绩有独立的 JSON 备份。

## 程序更新

**新解压的绿色版已预设 [88fcfnkh8c-star/hextech-aram-helper](https://github.com/88fcfnkh8c-star/hextech-aram-helper/releases)。** 正常启动约 3 秒后静默检查，即便一直挂在托盘也会每 30 分钟复查。可在「设置与数据 → 程序更新与分享」把间隔改成 5～1440 分钟（`app_update_check_minutes`）。

- **局内发现新版会等到对局结束再提醒**，每次运行对同一版本只主动提醒一次。主窗口顶部显示新版横幅，隐藏或最小化时还有托盘通知。点击通知或双击托盘图标可恢复窗口。横幅可收起、查看说明或忽略该版本。「检查程序更新」可以找回已忽略的版本。
- 结束对局并关闭同目录的其他助手实例，点 **「立即更新」** 并确认。绿色版会在校验通过后退出、替换程序文件并重启。源码版仅下载 ZIP，可打开所在文件夹并完整解压到新目录，源码会保留。
- 网络不畅或使用 `--offline` 时，从可信发布者获取原版 ZIP 和同名 `.zip.sha256`，放在同一目录。绿色版点击 **「本地包更新」**，直接选 ZIP，校验通过后自动安装并重启。也识别同名 `.sha256`。只要校验文件存在就必须匹配。若没有校验文件，只能检查 ZIP 完整性、路径和主程序结构，请确认文件来源可信。
- 取消「自动检查更新」仍可手动检查。清空发布源并回车或移出输入框可关闭联网检查。未配置过发布源的旧设置沿用预置源，已保存 `"update_source": ""` 的旧设置保持关闭。点击 **「恢复默认」** 可重新填入预置仓库。只填写可信来源。

| 来源 | 示例 |
| --- | --- |
| GitHub | `owner/repo` 或 `https://api.github.com/repos/owner/repo/releases/latest` |
| Gitee | `gitee:owner/repo` 或 `https://gitee.com/api/v5/repos/owner/repo/releases/latest` |
| 自托管清单 | `https://下载站域名/update-manifest.json` |

GitHub 仓库先查 Releases API，遇到超时、限流或其他网络错误时，依次从 jsDelivr、Fastly 和 GitHub Raw 读取 `main` 分支的 `update-manifest.json`。公开 GitHub Release 附件优先直连，连接失败且有合法的 SHA-256 时才依次尝试 `gh-proxy.com` 和 `ghfast.top`。联网更新必须有 SHA-256，哈希不符会立即停止。所有包均限制在 300 MiB 内，并检查 ZIP 完整性，拒绝路径穿越、链接及异常成员。

绿色版把下载包及更新脚本暂存于 `data/updates/`。脚本最多等待原进程 20 秒，跳过 `settings.json`、`data/personal.db*`、`data/cache/`、`data/icons/`、`data/updates/` 和 `logs/`。替换或启动失败时尝试回滚，可查看 `data/updates/apply-*/error.txt`。

## 打包、验证与发布更新

在 Windows x64 项目根目录执行。PyInstaller 只需安装到项目虚拟环境。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller --version
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts\build_release.py
.\dist\HextechAramHelper\HextechAramHelper.exe --check | Out-Host
.\dist\HextechAramHelper\HextechAramHelper.exe --offline --check | Out-Host
```

构建脚本通过 `prepare_brand_assets()` 将 `assets/hextech_emblem_raw.jpg` 居中裁切为圆角徽标，生成 256 像素 PNG 和七档分辨率的 ICO。仅当原图缺失时使用程序绘制的备用图标。源码从项目 `assets` 加载资源，绿色版优先使用程序旁的 `assets`，缺失的资源从 `_internal/assets` 加载。

PyInstaller 采用目录模式和无控制台入口，写入 Windows 文件版本，自动验证两条检查命令。从单独的干净目录压缩程序、PNG、ICO、离线样本及使用说明。`dist/` 下同时生成解压版、带版本号的 ZIP、`.zip.sha256` 和 `update-manifest.json`。项目根目录同步生成完全相同的清单，包含版本、中文说明、下载地址、发布页、字节数和 SHA-256。已经运行过的解压目录保留个人配置与数据。

1. 每次发新版同步提高 `src/hextech_aram/config.py` 中的 `APP_VERSION` 和 `pyproject.toml` 中的 `version`，完成测试和构建。
2. 构建默认使用 `88fcfnkh8c-star/hextech-aram-helper`。可追加 `--notes "本次更新说明"` 自定义清单说明，或用 `--repo owner/repo` 改变清单中的 GitHub 链接。自托管可用 `--download-url "https://下载站域名/更新包.zip"` 指定 ZIP 直链。自建发布源的用户需在设置中填写对应仓库或清单地址。
3. 在 GitHub 创建与版本匹配的正式 Release（本次为 `v0.3.1`），上传脚本生成的 `HextechAramHelper-v0.3.1-win64.zip` 和同名 `.zip.sha256`，填写更新说明并发布。确认附件可下载后，将根目录 `update-manifest.json` 随源码推送到仓库的 `main` 分支，供备用通道读取。CDN 缓存可能稍后刷新。
4. 用旧版的「检查程序更新」确认能发现新版。请直接使用构建原件，若再次打包须同步替换 ZIP、校验文件和清单。

### 原有源码打包与测试

```powershell
.\.venv\Scripts\python.exe scripts\package_desktop.py
.\.venv\Scripts\python.exe -m pytest
```

`package_desktop.py` 使用标准库生成 `dist/hextech-aram-helper.zip`，包含源码、启动脚本、内置样本、应用图标、文档和测试。解压到可写目录后按安装步骤创建虚拟环境。源码包不包含解释器、个人战绩、设置和运行缓存。

测试自动启用 Qt 离屏平台，不需要正在运行的游戏。测试用模拟客户端响应走完选人至结算，用 Pillow 绘制三张卡片并实际调用 Windows 简体中文 WinRT OCR。缺少系统识别功能会导致测试失败。

## 核心引擎接口

需要在交互式 Python 中使用接口时，可先在项目目录执行 `.\.venv\Scripts\python.exe -m pip install -e . --no-deps`。演练使用真实统计，队伍和战况由模拟器生成，示例不会写入个人战绩。

```python
from hextech_aram.data.repository import DataRepository
from hextech_aram.engine import DemoSimulator, Recommender

repo = DataRepository(offline=True)
demo = DemoSimulator(repo, seed=42)
engine = Recommender(repo)
state = demo.champ_select()
selection = engine.recommend_champ_select(state)
print(selection.weaknesses, selection.swaps[0].reasons)

cards = demo.augment_choices(state.hero_id, "黄金")
best = engine.recommend_augments(state.hero_id, cards)[0]
print(repo.get_augment(best.augment_id).name, best.reasons)
match = demo.live_match(state.hero_id, "混合", (best.augment_id,))
advice = engine.recommend_live_build(match)
print(advice.threat_summary, repo.get_item(advice.next_item).name)
record = demo.end_of_game(match, won=True)
```

- `augment_choices` 支持棱彩、黄金、白银和随机。每组在同一稀有度中按平滑胜率高、中、低各抽一张。`live_match` 支持重AP、重坦、高治疗和混合。
- `selection.bench` 按综合分列出可选英雄，`selection.swaps` 只保留分数提高的换人。比较换人前后的阵容，缺前排扣 0.05，缺持续输出扣 0.025。物理与法术人数差超过 2 时，每多一人扣 0.015。分数是排序依据，胜率差另见 `delta_win_rate`。
- 海克斯用英雄在当前分段的胜率作为 300 场先验，小样本标记沿用数据源。缺失统计的卡片排在末尾，不标最佳。英雄 S+、S、A、B、C 的胜率下限依次为 55%、53%、50%、48%、46%，海克斯则按相对英雄基准的平滑胜率差划分，下限依次为 +5、+3、+1、−1、−3 个百分点。低于 C 为 D。这些阈值和阵容加减分是本地经验规则。
- 局内威胁按敌方人数估算，一名英雄可同时贡献多个类别。核心路线优先匹配已有装备和海克斯联动，召唤师技能取当前分段最常见组合。离线保留 173 位英雄的名称与定位、238 个海克斯的词典，以及 39 位英雄的抽样统计。完整统计可通过同步获取。

### 只读监控与本地记录

```python
from hextech_aram.monitor import LcuClient, LiveClientMonitor, MatchOrchestrator
from hextech_aram.storage import MatchStore

store = MatchStore()
flow = MatchOrchestrator(repo, store, LcuClient(), LiveClientMonitor(repo))
snapshot = flow.poll_once()
print(snapshot.phase, snapshot.picked_augment_ids)
```

调用方持续复用同一个 `flow` 并定时调用 `poll_once()`。LCU 自动读取安装目录的 lockfile，必要时查询本机 LeagueClientUx 进程。两个客户端仅对 `127.0.0.1` 发起 HTTPS GET，忽略本地自签证书，禁用重定向。手动或 OCR 确认实际选择后调用 `flow.record_augment(augment_id)`。结算时合并已选海克斯，按对局 ID 去重。缺少胜负或英雄时等待下一次轮询。

默认战绩库位于 `data/personal.db`，使用 SQLite WAL。平均 KDA 对每场的 `(击杀 + 助攻) / max(死亡, 1)` 取平均。通过 `store.export_json(path)` 备份全部记录，`store.import_json(path)` 按对局 ID 合并，同 ID 以导入内容为准。备份可能包含玩家名称与备注。

### 本机 OCR

需要 Windows PowerShell、简体中文 OCR 语言功能和中文字体。全套测试用微软雅黑或黑体绘制三行文字并实际调用 WinRT，监控测试使用模拟的本机接口。

```python
from hextech_aram.ocr import AugmentMatcher, WinRtOcrEngine, capture_screen_regions

matcher = AugmentMatcher(repo.get_all_augments())
with WinRtOcrEngine() as ocr:
    texts = [ocr.recognize_image(card) for card in capture_screen_regions()]
    matches = matcher.match_card_texts(texts)
```

三张卡按屏幕位置返回。重复命中只保留置信度最高的一张。未命中或 `low_confidence` 为真时，可用 `matcher.search("珠光")` 手动核对。连续识别时在同一上下文内复用 `ocr`，退出时自动关闭 PowerShell。

## 数据约定

- [AramHex 胜率数据](https://github.com/czgreat/aramhex-data)由 czgreat 提供，采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅限非商用。离线样本筛选了热门英雄、常用组合、带中文效果的代表组合及装备关联。保留源统计的场次、胜率和全量排名，具体规则见 `data/fallback/meta.json`。
- [Riot Data Dragon](https://ddragon.leagueoflegends.com/api/versions.json) 补充英雄标签、英文名和召唤师技能。[CommunityDragon](https://raw.communitydragon.org/latest/) 按 ID 补充海克斯图标与标签，按中文名匹配竞技场效果。说明使用首项数值，可能与大乱斗实际数值有差异。没有同名说明及摘要时保留空值。
- `data/cache/aramhex/<patch>/normal/` 保存 18 份原始统计及 `static/` 静态资料。统计文件按清单 SHA-256 校验。快照未变且所有缓存复核通过时仅下载清单。第三方静态资料若没有提供上游校验值，首次下载采用 HTTPS 和结构检查，记录 SHA-256 供后续复核。JSON 离线包保留原始 UTF-8 文本和清单。
- 绿色版以可执行文件所在目录为基准读写数据。离线样本优先使用旁边的 `data/fallback/`，目录不存在时读取打包资源。源码版沿用项目根目录。`settings.json` 保存分段、手动切换的演练模式、热键、透明度、OCR、数据同步和更新偏好。三块 OCR 区域依次为左边距、上边距、宽度和高度，均按屏幕比例表示。
- `DataRepository` 默认按全分段查询，支持 `all`、`casual`、`mid`、`high`。同步后调用 `repo.load()` 更新内存数据。胜率和选取率为 0 到 1 的比例。统计包导入和同步在替换缓存前校验数据并建立 OCR 词典。统计包和战绩 JSON 导出都禁止覆盖程序、设置、战绩库以及内置样本。
- `IconCache` 按需下载到 `data/icons/`，英雄头像优先使用腾讯国服 CDN，失败时回退到 Data Dragon。有效缓存直接显示，损坏的图标重新下载。网络失败后，界面在 30 秒冷却结束后的下次请求重试。
