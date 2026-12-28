# 海克斯大乱斗助手 v1.1.7

Windows x64 桌面助手，采用 **384×630 极简竖版伴侣窗**。**绿色免安装版**解压后双击 `HextechAramHelper.exe`，**源码版**配置环境后双击 `start.bat`。首次体验可在待机页预览 HUD，也可以打开演练模式，无需启动游戏。

**v1.1.7** 自动适配普通三选一和城邦四选一。自动扫卡、F8 和截图导入都能识别带技能键或技能名的「快步」等强化。缺少本英雄当前分段的对局时，HUD、浮窗和主窗口会标明可用参考数据的来源。

助手采用透明双翼图标。四级游戏发现会依次检查运行中客户端的目录、注册表与安装清单、本机固定盘常用路径、客户端进程命令行。「连接诊断」把当前认证来源和发现的候选文件分开展示，空 lockfile 会单独标明。游戏和大厅窗口还会核对所属进程，避免把浏览器中的同名页面当作游戏。

- **三卡和四卡直贴 HUD** 用皇冠、星星、骰子和礼盒区分首选、可选、建议重随和神秘卡。三行分别显示建议与梯队、平滑胜率与相对涨幅、卡名与联动装备或场次。透明档保留深色雾面底衬。贴片高 68 逻辑像素，默认位置宽度上限为 232 逻辑像素，小窗口和高缩放下自动适配卡内空间。鼠标可穿透贴片操作游戏。
- **按住 F1 看出装**，松开收起。主窗口与浮窗可切换最多三套出装，★ 标出智能推荐。点击方案固定本局选择，再点一次恢复自动推荐。F1 抽屉同步显示方案、胜率和下一件装备。也可以把鼠标移入游戏右上角热区，移开后延迟 1.8 秒收起。
- **本英雄优选海克斯 Top 4** 在局内没有候选卡时显示，位于「敌我 10 人实时战况」下方。按当前分段和策略排序，跳过已选和无样本项，每行显示图标、名称、稀有度色点和平滑胜率。悬停可查看样本场次与效果。

程序优先读取已校验的本地统计缓存，缺失或损坏时使用内置 16.24 样本。图标优先读取磁盘缓存，缺图时暂用名称首字占位。联网启动约 4 秒后，助手会在空闲时为当前分段的前 16 个热门海克斯补齐缺失图标。数据同步完成后，可见图标会重新检查缓存，联网时自动补取缺图，下载完成即刷新。

**非官方社区项目，仅限个人学习与非商用。** 本助手未经 Riot Games 认可或赞助，文中的观点和建议均不代表 Riot Games。胜率反映历史样本中的相关性，不能证明某件装备或某个海克斯会导致胜负，也不保证本局结果。AramHex 胜率数据采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)。

## 给朋友分享绿色版

1. 构建绿色版后，将原始 `dist/HextechAramHelper-v1.1.7-win64.zip` 和同名 `.zip.sha256` 发给朋友。不要转发已经运行过的目录，其中可能有个人战绩和配置。
2. 在 Windows x64 上核对校验值，将整个 ZIP 解压到可写目录。进入 `HextechAramHelper` 文件夹，保留 `_internal` 和 `使用说明.txt`，双击 `HextechAramHelper.exe`。无需安装 Python。OCR 依赖系统的 Windows PowerShell 和简体中文识别功能。
3. 首次启动可直接使用内置样本，稍后自动同步完整数据。想全程离线演练时，从解压目录运行 `.\HextechAramHelper.exe --offline --demo --overlay`。迁移时先退出程序，再复制整个目录。

```powershell
$zip = '.\HextechAramHelper-v1.1.7-win64.zip'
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
| 检查当前数据、mss 截图后端和 OpenCV 标题预处理 | `.\start.bat --check` |
| 导出完整缓存 | `.\start.bat --export .\aramhex.json` |
| 从可信本地包导入 | `.\start.bat --import .\aramhex.json` |
| 用本机 16.24 缓存重建样本 | `.\.venv\Scripts\python.exe scripts\build_fallback.py` |
| 运行全套测试，含真实 WinRT 中文识别 | `.\.venv\Scripts\python.exe -m pytest` |

## 实机操作

1. 建议以**无边框窗口化**运行游戏。正常启动即监控实机，约每 1.7 秒查询本机只读接口，`--offline` 也可使用。导航下方显示客户端启动、连接与召唤师名、对局加载等状态。点击「连接诊断」或打开「⚙ 设置 → 游戏 HUD」后，助手会自动检查客户端窗口、LCU 与 lockfile、游戏客户区、Live Client 2999 和 WinRT 中文 OCR。各项结果陆续显示，可点击「刷新诊断」重新检测。
2. 默认进游戏时收起主窗口和浮窗。在结算或回到选人时，助手会恢复因开局而隐藏的主窗口。加载取消或游戏崩溃后，连续两次检测到断连也会恢复自动隐藏的主窗口。手动隐藏和演练模式不受影响。在「⚙ 设置 → 游戏 HUD」可分别调整进局隐藏、进局显示浮窗、结算恢复和关闭到托盘。
3. 默认在局内游戏位于前台时，约每 200 毫秒检查一次标题。至少两张不同的卡高置信度命中时，会在对应的三张或四张卡上显示可点击穿透的贴片。已认全的静态画面直接复用，漏读的卡位会定期补识。画面变化时先检查暗底和笔画特征，预筛未通过且画面没有剧烈闪变时，约每秒补探一次。连续两帧未命中会收起推荐。切屏期间因窗口变化中止的识别会保留候选。确认识别失败或关闭自动扫描时会清除自动候选，保留手工输入。按 **F8** 手动识别当前候选，主窗口隐藏时会展开迷你浮窗。可手动补全名称或导入本机截图。请在游戏中自行选择，再点「就它啦」「选它」或「选这个」更新助手记录。
4. 按 **F9** 显示或隐藏置顶浮窗。拖动标题栏移动位置，点击「收起」保留标题小条。浮窗与设置页的透明度滑块实时联动，范围为 30%～100%。
5. 按 **F10** 或点击顶栏「隐」可隐藏全部窗口并暂停局内提示。悬停托盘图标可查看暂停状态和恢复热键。再次按键恢复之前可见的窗口，实机局内优先显示浮窗。局内用 **F9** 或托盘菜单重新显示浮窗也会恢复提示。需要主窗口时点击浮窗上的「主窗口」或双击托盘图标。
6. 关闭主窗口时默认询问最小化到托盘或直接退出。选择「取消」会留在原窗口。勾选「记住我的选择」后，可在「⚙ 设置 → 游戏 HUD → 关闭主窗口时」改回每次询问。托盘模式保留监控和热键，没有可用托盘时最小化到任务栏。双击托盘图标恢复主窗口，右键可切换窗口、识别、预览 HUD 或退出。托盘和设置里的「退出程序」会直接退出。

主面板默认 384×630，最小 356×540，随屏幕可用区域调整。拖动标题栏移动窗口，拖动右侧或底边调整大小。点击齿轮左侧的展开按钮切换至 760 像素宽的双栏视图，再点收窄。以上尺寸均不含外围投影。浮窗宽 304 像素，折叠后约 38 像素高。设置中的三组热键可改为 `Alt+Q`、`Ctrl+Shift+X` 等不同组合。按回车或移出输入框即注册并保存，冲突时保留已注册的原组合。升级时如原有按键占用了 F10，助手会保留原绑定，并为隐藏操作选用空闲的 F9 或 F8，实际组合以底栏和设置页为准。

单实例唤醒以当前 Windows 用户和登录会话为范围。再次启动会恢复托盘或最小化窗口，收到原实例确认后第二个进程才退出。原实例正在退出时，后启动的进程会重试接管。大厅和选人时，主面板优先贴在客户端右侧，空间不足时尝试左侧。面板与客户端保留 2 像素间隙，靠近客户端的一侧不显示投影。手动拖动后暂停吸附，直到客户端明显移动、调整大小或进入新阶段。

游戏在前台时，按住 **F1** 查看出装抽屉，松开即收起。鼠标移入游戏客户区右上角的 48×48 逻辑像素热区也会显示抽屉，移出后保留 1.8 秒。「⚙ 设置 → 游戏 HUD」可切换策略、贴片位置、背景和左右热区。待机页、设置和托盘都能预览 5 秒，再点一次提前结束。预览不会改动本局候选和已选。按住键可选 F1～F11 或禁用，遇到相同功能键时优先保留原全局热键。切出游戏或最小化时，助手暂时收起贴片和抽屉，保留本局候选。切回后恢复贴片和按键、热区检测，并重新置顶可见的浮窗。

整卡和标题校准都对齐游戏客户区，支持窗口化及副屏，没有可用游戏窗口时按主屏预览。宽高比超过 1.85 时，默认整卡和标题区都按居中 16∶9 画幅定位。默认区域支持自动判断三卡和四卡。手动校准会让对应的识别方式固定使用原来的三个选框。点击「恢复默认区域」可重新启用自适应。

自动标题识别使用 `settings.json` 中的 `card_title_regions`，每张卡依次为左边距、上边距、宽度和高度，均相对于游戏客户区。`ocr_regions` 用于整卡识别和导入截图。在「⚙ 设置 → 热键与识别」分别校准整卡区域和自动扫卡标题。拖动框体平移，拖边或角调整大小，按回车保存，按 Esc 放弃。

按 F8 时，如果游戏在前台，或助手在前台且游戏窗口可见，助手会截取游戏客户区。其他情况下截取主屏，方便在看图软件中测试。旧版定时识别默认关闭，仅在关闭「后台自动扫卡」时生效。开启后在局内游戏位于前台且没有候选卡时约每 5.1 秒尝试一次，截图前再次核对游戏窗口句柄和前台状态，仅采纳三张或四张全部高置信度命中的结果。所有选择都由玩家在游戏中自行操作。

彻底退出会关闭浮窗、注销热键并回收 WinRT 识别进程。同步和图标下载在读取分块时检查退出信号，一般后台任务共用 2.5 秒退出等待时间。手动战绩更正由独立短锁保护，退出和启动更新前会等数据库事务完成。助手不注入游戏、不读写游戏进程内存、不模拟按键。窗口、按住键和光标均通过只读 Win32 查询，不安装键鼠钩子。截图在本机内存中裁剪，文字识别通过匿名管道交给本机 PowerShell。

## 三个视图与演练

| 入口 | 可执行的操作 |
| --- | --- |
| 对局 | 待机时搜索英雄或海克斯、点选热门推荐。选人时查看核心装备、技能、阵容短板和候补建议。局内展开十人战况，可分队查看等级、K/D/A、六件装备和复活倒计时。点击「快搜」手动补全卡名、撤销或清空已选。默认显示左、中、右三个位置，识别到四选一后按从左到右的顺序显示卡1至卡4。 |
| 榜单 | 切换英雄榜与海克斯榜，按名称搜索，按定位或稀有度筛选。点一行查看内联攻略，展开窗口后左右对照。英雄详情可模拟三选一，海克斯详情按当前样本展示加权胜率、平均涨幅和最多 10 位适配英雄。 |
| 战绩 | 查看总场次、总胜率、近 20 场胜率和个人英雄、海克斯统计。点击对局卡片编辑海克斯和备注或删除对局。「操作」菜单可补录、导入或导出 JSON。 |
| ⚙ 设置 | 调整 HUD、热键、浮窗和识别区域，管理数据同步、离线包、程序更新与演练场景，查看来源与许可。 |

顶部可切换全体、娱乐、中分和前 5% 分段，胜率榜与推荐随之更新。策略胶囊在「稳健」和「追胡」之间切换，影响推荐排序。内置样本保留 173 位英雄名册和 39 位英雄的抽样统计。其余英雄显示缺失值，联网同步或导入完整包后即可查询完整统计。技能和海克斯使用所选分段。核心出装优先使用前 5% 分段统计，样本不足时回退到全体。选人页显示 AramHex 首套，英雄榜按原始顺序列出各套的装备、胜率、登场率和场次。点击榜单方案可比较购买顺序，不影响本局选择。

内置样本保留 AramHex 全部 238 条海克斯记录，其中 234 条进入普通榜单，另外 4 条为五杀乐队主题局专属强化。「厄运」只能在 18 级时选择，其胜率只反映打到这个阶段的对局。

候补英雄综合分提高且胜率不低于当前英雄时显示「必换」。综合分提高但该英雄的分段胜率较低时显示「可补」。综合分没有提高或缺少可比样本时显示「留着」。

打开演练后真实轮询暂停。从「⚙ 设置 → 演练与声明」选择选人、三选一、局内或模拟结算场景。三选一可指定棱彩、黄金、白银或随机稀有度。局内可切换混合、重法术、重坦、高回复阵容。**模拟结算不会自动写入战绩**，需要在「战绩 → 操作」点「写入模拟战绩」。切回实机即恢复轮询。

实机根据局内和结算信息识别 ARAM、KIWI 等大乱斗模式，缺少模式时参考 [Riot 队列编号](https://static.developer.riotgames.com/docs/lol/queues.json)。识别出 CLASSIC 等其他模式时，界面会提示不自动记录。旧版接口完全不提供模式和队列信息时，仍按原逻辑保存完整结算，可在个人战绩页核对。自动结算按对局 ID 只新增一次，保留已有的手工校正和备注。结算期间增删本局海克斯也会同步到对应战绩。更正操作绑定当前对局 ID 和局次。断连后在对局页增删海克斯不会改写上一局，如需更正历史记录，请在战绩页编辑。

## 数据同步与镜像加速

在「⚙ 设置 → 数据与更新」选择下载源。正常启动约 3 秒后，若正在使用兜底样本、从未同步或达到间隔，助手会在后台同步一次。间隔默认 6 小时，可设为 1～168 小时，在启动时判断。演练模式和 `--offline` 会跳过自动同步与自动检查程序更新。上次成功时间会写入设置，失败时保留现有数据并在状态栏提示。在联网模式下随时可以点「立即同步」。

- **自动回退**依次尝试 GitHub 原始文件、jsDelivr 和 Fastly。清单与每个统计文件分别选择来源。下载超时、状态码异常或哈希不符时切换镜像。若清单含整数 `seq`，两个 CDN 优先使用 `@data-v{seq}` 获取统计文件，404 时再请求 `@main`。
- **指定来源**可锁定某个预设源。「自定义地址」填写包含 `latest.json` 的目录，使用 HTTPS，本机测试也支持 `http://127.0.0.1:端口` 和 `http://localhost:端口`。有效的自定义镜像不可用时再试预设源。请使用可信镜像，清单决定统计文件的校验值。
- 镜像适用于 AramHex 胜率统计。静态资料来自 Data Dragon 和 CommunityDragon。若网络环境受限，可以从有完整缓存的电脑导出统计 JSON，再在另一台电脑导入。个人战绩有独立的 JSON 备份。

## 程序更新

**新解压的绿色版已预设 [88fcfnkh8c-star/hextech-aram-helper](https://github.com/88fcfnkh8c-star/hextech-aram-helper/releases)。** 正常启动约 3 秒后静默检查，即便一直挂在托盘也会每 30 分钟复查。可在「⚙ 设置 → 数据与更新」把间隔改成 5～1440 分钟（`app_update_check_minutes`）。

- **局内发现新版会等到对局结束再提醒**，每次运行对同一版本只主动提醒一次。主窗口顶部显示新版横幅，隐藏或最小化时还有托盘通知。点击通知或双击托盘图标可恢复窗口。横幅可收起、查看说明或忽略该版本。「检查程序更新」可以找回已忽略的版本。
- 结束对局并关闭同目录的其他助手实例，点 **「立即更新」** 并确认。绿色版会在校验通过后退出、替换程序文件并重启。源码版仅下载 ZIP，可打开所在文件夹并完整解压到新目录，源码会保留。
- 网络不畅或使用 `--offline` 时，从可信发布者获取原版 ZIP 和同名 `.zip.sha256`，放在同一目录。绿色版点击 **「本地包更新」**，直接选 ZIP，校验通过后自动安装并重启。也识别同名 `.sha256`。只要校验文件存在就必须匹配。安装前还会检查运行库、Qt 组件、图标和内置样本。缺少校验文件时会显示「未附带校验文件，仅限可信来源」，默认取消。确认来源可信后才能继续安装。
- 取消「自动检查更新」后仍可手动检查。只有配置缺少 `update_source` 键时才采用预置仓库。旧版已保存的空值会继续关闭联网检查，点击 **「恢复默认」** 可重新启用。只填写可信来源。

| 来源 | 示例 |
| --- | --- |
| GitHub | `owner/repo` 或 `https://api.github.com/repos/owner/repo/releases/latest` |
| Gitee | `gitee:owner/repo` 或 `https://gitee.com/api/v5/repos/owner/repo/releases/latest` |
| 自托管清单 | `https://下载站域名/update-manifest.json` |

GitHub 仓库先查 Releases API，遇到超时、限流或其他网络错误时，依次从 jsDelivr、Fastly 和 GitHub Raw 读取 `main` 分支的 `update-manifest.json`。公开 GitHub Release 附件优先直连，连接失败且有合法的 SHA-256 时才依次尝试 `gh-proxy.com` 和 `ghfast.top`。联网更新必须有 SHA-256，哈希不符会立即停止。所有包均限制在 300 MiB 内，并检查 ZIP 完整性，拒绝路径穿越、链接及异常成员。

绿色版把下载包及更新脚本暂存于 `data/updates/`。脚本最多等待原进程 20 秒，跳过 `settings.json`、`data/personal.db*`、`data/cache/`、`data/icons/`、`data/updates/` 和 `logs/`。新版完成初始化并进入事件循环后才写入健康标记。收到确认后脚本才删除旧版备份。替换失败、新版提前退出或 15 秒内未确认时，脚本会回滚并重启旧版，保留失败备份。可在 `data/updates/apply-*/` 中查看 `update.log`、`error.txt` 和 `backup/`。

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

构建脚本通过 `prepare_brand_assets()` 去除 `assets/hextech_emblem_raw.jpg` 与四边连通的黑色背景，保留宝石内部暗纹，生成 256 像素透明 PNG 和 16、20、24、32、40、48、64、128、256 像素九档 ICO。仅当原图缺失时使用程序绘制的备用图标。源码从项目 `assets` 加载资源，绿色版优先使用程序旁的 `assets`，缺失的资源从 `_internal/assets` 加载。

PyInstaller 采用目录模式和无控制台入口，写入 Windows 文件版本。显式收集 mss 的 Windows GDI 后端和 cv2，排除测试、科学计算开发工具和未使用的视频编解码插件。两条检查命令都从打包版导入 mss、cv2，用内存中的小图验证标题预处理，输出数据概况和依赖版本，无需截屏或打开游戏。脚本还会启动两个真实的离屏 EXE 进程，验证新图标加载、健康标记、隐藏主窗口的唤醒和 `OK` 应答。自检使用独立管道与临时数据库，不注册全局热键。

构建脚本从干净目录压缩程序、PNG、ICO、离线样本和使用说明，在 `dist/` 下生成解压版、带版本号的 ZIP、`.zip.sha256` 和 `update-manifest.json`。项目根目录同步生成相同清单，包含版本、中文说明、下载地址、发布页、字节数和 SHA-256。脚本同时生成源码包。验证通过后，脚本只清理版本号与本次构建不同且文件名和 SHA-256 均通过校验的便携版 ZIP 及其校验文件，保留源码包、未验证的文件和解压目录中的个人配置与数据。

1. 每次发新版同步提高 `src/hextech_aram/config.py` 中的 `APP_VERSION` 和 `pyproject.toml` 中的 `version`，完成测试和构建。
2. 构建默认使用 `88fcfnkh8c-star/hextech-aram-helper`。可追加 `--notes "本次更新说明"` 自定义清单说明，或用 `--repo owner/repo` 改变清单中的 GitHub 链接。自托管可用 `--download-url "https://下载站域名/更新包.zip"` 指定 ZIP 直链。自建发布源的用户需在设置中填写对应仓库或清单地址。
3. 在 GitHub 创建与版本匹配的正式 Release（本次为 `v1.1.7`），上传脚本生成的 `HextechAramHelper-v1.1.7-win64.zip` 和同名 `.zip.sha256`，填写更新说明并发布。确认附件可下载后，将根目录 `update-manifest.json` 随源码推送到仓库的 `main` 分支，供备用通道读取。CDN 缓存可能稍后刷新。
4. 用旧版的「检查程序更新」确认能发现新版。请直接使用构建原件，若再次打包须同步替换 ZIP、校验文件和清单。

### 刷新源码包与回归测试

```powershell
.\.venv\Scripts\python.exe scripts\package_desktop.py
.\.venv\Scripts\python.exe -m pytest
```

可单独运行 `package_desktop.py` 重新生成 `dist/hextech-aram-helper.zip`，包含源码、启动与构建脚本、内置样本、应用图标、文档、测试及同版本更新清单。解压到可写目录后按安装步骤创建虚拟环境。源码包不包含解释器、个人战绩、设置和运行缓存。

测试自动启用 Qt 离屏平台，不需要正在运行的游戏。测试用模拟客户端响应走完选人至结算，用合成帧和固定 OCR 坐标验证三卡与四卡切换、漏读补识、超宽屏和技能标题，另用 Pillow 绘制卡片并实际调用 Windows 简体中文 WinRT OCR。缺少系统识别功能会导致测试失败。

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
best = engine.recommend_augments(state.hero_id, cards, strategy="balanced")[0]
print(repo.get_augment(best.augment_id).name, best.action_label, best.reasons)
board = engine.list_global_augments(band="all", rarity="gold", query="")
print(board[0].name, board[0].weighted_win_rate, board[0].top_heroes)
match = demo.live_match(state.hero_id, "混合", (best.augment_id,))
advice = engine.recommend_live_build(match)
print(advice.threat_summary, repo.get_item(advice.next_item).name)
record = demo.end_of_game(match, won=True)
```

- `augment_choices` 支持棱彩、黄金、白银和随机。每组在同一稀有度中按平滑胜率高、中、低各抽一张。`live_match` 支持重AP、重坦、高治疗和混合。
- `selection.bench` 按综合分列出可选英雄，`selection.swaps` 只保留分数提高的换人。比较换人前后的阵容，缺前排扣 0.05，缺持续输出扣 0.025。物理与法术人数差超过 2 时，每多一人扣 0.015。分数是排序依据，胜率差另见 `delta_win_rate`。
- 海克斯用英雄在当前分段的胜率作为 300 场先验，小样本标记沿用数据源。缺失统计的卡片排在末尾，不标最佳。英雄 S+、S、A、B、C 的胜率下限依次为 55%、53%、50%、48%、46%，海克斯则按相对英雄基准的平滑胜率差划分，下限依次为 +5、+3、+1、−1、−3 个百分点。低于 C 为 D。这些阈值和阵容加减分是本地经验规则。
- 稳健上分（`balanced`）按平滑胜率排序。娱乐追胡（`highroll`）另加按 100 场先验估计的正向涨幅，平滑涨幅达到 2 个百分点和正向棱彩各加 0.01 分，不足 50 场时排序分以英雄基准封顶。两种策略展示同一套平滑胜率。第一名有样本且相对基准的涨幅至少为 −1.5 个百分点时标「首选」，低于基准至少 2.5 个百分点或 D 级建议重随。
- 推荐结果的 `action_label` 仍为「首选 / 可选 / 建议重随 / 暂无样本」。首选达到 S+ 或涨幅至少 5 个百分点显示「闭眼冲」，其余首选显示「就选它」。可选卡涨幅至少 1 个百分点显示「不错哟」，其余显示「稳稳拿」。重随、完全无统计、待识别分别对应「快换掉」「神秘卡」「…瞅瞅看」。梯队从 S+ 到 D 依次配「夯、猛、香、稳、悬、逃」。
- 本英雄当前分段没有样本时，推荐结果仍保留 `games=0`、`action_label="暂无样本"`、`is_best=False`。若有同英雄全分段数据，显示该英雄的平滑胜率、相对全分段基准的涨幅、梯队和场次（`reference_source="all_band"`）。否则尝试显示全分段、全英雄的加权胜率、平均涨幅、梯队和总场次（`reference_source="global"`）。两种数据均标为「参考」，不参与当前分段的排序和首选判定。离线样本只包含部分对局，「快步」等卡可能仍无统计，需同步或导入完整统计包才能看到更多数据。
- `list_global_augments` 和 `AugmentMatcher.search` 默认排除城邦及五杀乐队主题强化，传入 `include_event_choices=True` 可将它们纳入结果。`recommend_augments` 可直接为实际出现的主题强化评分。
- `list_global_augments` 按分段和数据快照缓存全榜。加权胜率为总胜场除以总场次，平均涨幅为有样本英雄的平滑胜率差的算术平均。最适配英雄需有至少 50 场，按平滑涨幅和场次降序取前十。无样本海克斯排在末尾，不评级。
- 局内威胁按敌方人数估算，一名英雄可同时贡献多个类别。核心路线优先匹配已有装备和海克斯联动，召唤师技能取当前分段最常见组合。`advice.routes` 中的方案索引从 0 开始，传入 `engine.recommend_live_build(match, route_index=1)` 可查看第二套的进度和备选装备。

### 只读监控与本地记录

```python
from hextech_aram.monitor import LcuClient, LiveClientMonitor, MatchOrchestrator
from hextech_aram.storage import MatchStore

store = MatchStore()
flow = MatchOrchestrator(repo, store, LcuClient(), LiveClientMonitor(repo))
snapshot = flow.poll_once()
print(snapshot.phase, snapshot.picked_augment_ids)
```

调用方持续复用同一个 `flow` 并定时调用 `poll_once()`。两个客户端仅对 `127.0.0.1` 发起 HTTPS GET，忽略本地自签证书，禁用重定向。LCU 阶段为字符串 `"None"` 时仍会查询 2999，游戏最小化也能保留对局。`InProgress` 阶段按以下条件显示内容。

| 局内状态 | 快照信号与界面行为 |
| --- | --- |
| 加载中 | `is_loading=True`，等待局内接口首次就绪。 |
| 短暂超时 | `live_stale=True`，最多沿用 6 秒内确认的本局英雄，保留 F1 和 HUD。 |
| 身份未确认 | `identity_unconfirmed=True`，同名歧义或数据过期时暂停英雄推荐。 |
| 已就绪 | `live_match` 包含已确认的本机英雄及本次战况。 |

手动更正时传入 `flow.replace_augments(ids, game_generation=snapshot.game_generation, match_id=snapshot.match_id)`，使用当前快照里的两个标识。结算按对局 ID 去重，缺少胜负或英雄时等待下一次轮询。

默认战绩库位于 `data/personal.db`，使用 SQLite WAL。平均 KDA 对每场的 `(击杀 + 助攻) / max(死亡, 1)` 取平均。通过 `store.export_json(path)` 备份全部记录，`store.import_json(path)` 按对局 ID 合并，同 ID 以导入内容为准。备份可能包含玩家名称与备注。

### 本机 OCR

需要 Windows PowerShell、简体中文 OCR 语言功能和中文字体。自动扫描优先用 mss 一次截取标题宽带（居中 16∶9 画幅的横向 7%～93%、纵向 31%～50%），失败时回退至 Pillow。WinRT 返回每行文字和边界，助手排除自身可见窗口，把同列的换行标题合并后选出最可信的一行。四列直接按从左到右分配卡位。只有两列或三列命中时，比较三卡和两种四卡间距的中心位置，再按实测位置补识缺失的卡位。默认标题框纵向覆盖 35.5%～44%。

F8 和截图导入先在同一帧定位标题。四卡标题有漏读、低置信度或可能换行时，会按识别到的间距补读整卡。导入测试图也支持三行或四行纯标题、三列或四列紧密并排的卡片。已定位的标题允许技能键或技能名出现在前后，例如「快步（E）」「静电力场 - 快步」「珠光手镯：曼舞手雷」。整卡说明沿用较严格的短名匹配，减少正文中的「力量」「快步」误报。

内置离线样本和完整数据包都通过 `static/cherry-augments.json` 提供额外的官方名称。识别出「心灵净化」等暂无 AramHex 统计的卡时，直贴 HUD 显示「神秘卡」和原名，其他卡照常推荐。补充名称参与三卡和四卡检测，不进入海克斯榜。若要识别更新的卡片，请同步或导入完整数据包。

本地调用可直接复用当前数据快照的匹配器。

```python
from hextech_aram.ocr import GameAugmentScanner, WinRtOcrEngine, capture_screen

matcher = repo.snapshot.matcher
with WinRtOcrEngine() as ocr:
    with capture_screen() as frame:
        result = GameAugmentScanner(ocr, matcher).scan_frame(frame)
```

当 `result.active` 为真时，`result.cards` 从左到右返回三个或四个卡位。重复命中只保留置信度最高的一张。仅在补充词典中的卡保留中文名，`augment_id` 为空。有统计 ID 但缺少当前英雄样本的卡仍保留 ID。连续识别时在同一上下文内复用引擎和扫描器，退出时自动关闭 PowerShell。

## 数据约定

- [AramHex 胜率数据](https://github.com/czgreat/aramhex-data)由 czgreat 提供，采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅限非商用。离线样本筛选了热门英雄、常用组合、带中文效果的代表组合及装备关联。保留源统计的场次、胜率和全量排名，具体规则见 `data/fallback/meta.json`。
- [Riot Data Dragon](https://ddragon.leagueoflegends.com/api/versions.json) 补充英雄标签、英文名和召唤师技能。[CommunityDragon](https://raw.communitydragon.org/latest/) 按 ID 补充海克斯图标与标签，按中文名匹配竞技场效果。说明使用首项数值，可能与大乱斗实际数值有差异。没有同名说明及摘要时，助手会为五杀乐队的四张主题卡补充对应技能的强化效果，其余卡片保留空值。
- `data/cache/aramhex/<patch>/normal/` 保存 18 份原始统计及 `static/` 静态资料。统计文件按清单 SHA-256 校验。快照未变且所有缓存复核通过时仅下载清单。第三方静态资料若没有提供上游校验值，首次下载采用 HTTPS 和结构检查，记录 SHA-256 供后续复核。JSON 离线包保留原始 UTF-8 文本和清单。
- 绿色版以可执行文件所在目录为基准读写数据。离线样本优先使用旁边的 `data/fallback/`，目录不存在时读取打包资源。源码版沿用项目根目录。`settings.json` 保存分段、热键、透明度、OCR、数据同步和更新偏好。演练仅在本次运行生效，点击「切回实机」或重启即可恢复监控。每个 OCR 校准框的四个数值依次为左边距、上边距、宽度和高度，均按屏幕比例表示。
- `DataRepository` 默认按全分段查询，支持 `all`、`casual`、`mid`、`high`。同步后调用 `repo.load()` 更新内存数据。胜率和选取率为 0 到 1 的比例。统计包导入和同步在替换缓存前校验数据并建立 OCR 词典。统计包和战绩 JSON 导出都禁止覆盖程序、设置、战绩库以及内置样本。
- `IconCache` 按需下载到 `data/icons/`，英雄头像优先使用腾讯国服 CDN，失败时回退到 Data Dragon。有效缓存直接显示，损坏的图标重新下载。网络失败后，界面在 30 秒冷却结束后的下次请求重试。启动时会清理图标目录中上次中断遗留的 `.hexicon-*.tmp`。
