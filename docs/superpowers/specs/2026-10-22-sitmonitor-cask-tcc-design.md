# SitMonitor 迁移到签名 .app + Homebrew Cask —— 消除 TCC 授权反复失效

日期: 2026-10-22
状态: 待实施

## 1. 问题

macOS 反复弹出「"python3.12" 想要控制"System Events"」和摄像头授权请求。

根因是两件事叠加：

```
sit-monitor 以 Homebrew venv 方式运行
  → 进程身份 = /opt/homebrew/Cellar/python@3.12/<版本>/.../bin/python3.12
  → TCC 按可执行文件完整路径记授权
  → brew 每次升级 python@3.12 都换 Cellar 路径 → 旧授权作废 → 重新弹窗
```

TCC 数据库证据（`auth_value` 2=已允许，0=已拒绝）：

| service | python@3.12 版本 | auth | 时间 |
|---|---|---|---|
| Camera | 3.12.12_2 | 2 | 2026-03-02 12:38 |
| Camera | 3.12.13 | 2 | 2026-03-20 14:10 |
| AppleEvents | 3.12.13 | **0** | 2026-03-23 03:35 |
| Camera | 3.12.13_2 | 2 | 2026-06-07 12:02 |
| Camera | 3.12.13_4 | 2 | 2026-06-19 21:13 |
| Camera | 3.12.14 | 2 | 2026-08-15 13:15 |
| AppleEvents | 3.12.14 | 2 | 2026-09-08 11:26 |
| Camera | 3.12.15 | 2 | 2026-10-11 12:07 |
| AppleEvents | 3.12.15 | 2 | 2026-10-11 12:23 |
| Camera | 3.12.15_1 | 2 | 2026-10-22 07:32 |
| AppleEvents | 3.12.15_1 | 2 | 2026-10-22 07:55 |

共 8 次路径轮换。最近一次由 `com.github.domt4.homebrew-autoupdate`
在 2026-10-21 23:02 升级 python@3.12 到 3.12.15_1 触发。
2026-03-23 那次 AppleEvents 被拒绝（auth_value 0），期间"是否在用电脑"判断静默降级。

AppleEvents 的 `indirect_object_identifier` 全部是 `com.apple.systemevents`，
没有 Chrome / Safari 条目 —— 说明那些分支从未执行，弹窗来自最先运行的
`platform_mac.py:_detect_browser()`。

## 2. 验收判据

执行 `brew reinstall python@3.12` 后，Camera 与 AppleEvents 均不再弹窗。

该判据可主动触发验证，不依赖等待下一次 autoupdate。

## 3. 已决定的设计分叉

| 分叉 | 决定 | 理由 |
|---|---|---|
| brew formula 定位 | **改成装 .app**（而非废弃 formula 或双轨并存） | 保住 `brew upgrade` 工作流 + 单一真相源；双轨已导致 1.5.2 vs 1.5.8 漂移 |
| 签名发生在哪 | **本机构建+签名，手工上传 Release** | 签名私钥不出本机；公证已被 Apple 协议过期堵死，CI 全自动的价值本就打折 |
| Formula 还是 Cask | **Cask** | 装预构建 .app 是 Cask 职责；formula 往 /Applications 写违背惯例；卸载更干净；AMFI 坑消失 |
| Firefox 媒体暂停 | **默认放弃按键暂停**，留 settings 开关默认关 | 合成按键必然需要 Accessibility，换 API 只是把弹窗换个名字 |

### 3.1 为什么 adhoc 签名不行

`/Applications/SitMonitor.app`（189M，构建于 2026-07-09）与 GitHub Releases 上
v1.5.8 的 `SitMonitor-macOS.dmg`（102MB）**都是 adhoc 签名**：

- `SitMonitor.spec:89` 是 `codesign_identity=None`
- `.github/workflows/build.yml:51-80` 只有 PyInstaller + hdiutil，无 codesign 步骤
- `codesign -dv` 实测：`Signature=adhoc`、`TeamIdentifier=not set`

TCC 对 adhoc 签名的 app 按 cdhash 记授权，每次重新构建 hash 就变、授权照样失效 ——
只是把「python 升级时失效」换成「app 重建时失效」。

**必须用 Developer ID 签名**才能拿到稳定的 designated requirement。
证书实测有效：`Developer ID Application: Benjia Zou (Z7GYVJPHBQ)`。

公证（notarize）**不影响 TCC**，只管 Gatekeeper 分发。
`xcrun notarytool` 实测返回 `403 A required agreement is missing or has expired`，
但这不阻塞本设计 —— 见 6.1 的 quarantine 处理。

## 4. B —— 消除 System Events 调用

两处调用都在「该休息了就暂停浏览器视频」功能里。

### 4.1 `platform_mac.py:82-93` `_detect_browser()`

改用 Quartz：

```
CGWindowListCopyWindowInfo(
    kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
    kCGNullWindowID)
```

取 `kCGWindowOwnerName`，与 `_BROWSERS` 匹配。

不需要任何权限 —— owner name 是公开信息，只有窗口标题与画面内容才要
Screen Recording。依赖现成：`idle.py:16` 已在 import Quartz。

### 4.2 `platform_mac.py:168` `key code 49`

不能用 Quartz 替代。合成按键本质上要 Accessibility 权限，换 API 只是把弹窗
从 Automation 换成 Accessibility。

改为：Firefox 分支不再抢焦点发按键，直接放弃暂停并记一条 debug 日志。
现有代码在 `_is_browser_playing_media()` 为假时本就 `return False`，
该功能对 Firefox 一直是「尽力而为」。

新增 settings 开关 `media_pause_firefox_keystroke`，**默认 false**。
打开后行为回到现状（需手工授权一次 Accessibility）。

### 4.3 不动的部分

Chrome / Safari 分支用各自 app 的 `do JavaScript`，那是对 Chrome / Safari 的
Automation，不碰 System Events，且 TCC 无记录（从未执行）。保持不动。

## 5. A —— 组件与数据流

### 5.1 组件职责

| 组件 | 职责 | 变更 |
|---|---|---|
| `pyproject.toml` | 版本唯一真相源 | 不变 |
| `SitMonitor.spec` | PyInstaller 打包配置 | 修 bug：`CFBundleVersion` / `CFBundleShortVersionString` 硬编码 `1.5.2`，改为从 pyproject 动态读 |
| `build_signed.sh` | 现有的构建+签名+公证脚本 | 改造：摘掉已失效的公证步骤，加第 7 节的验证闸，末尾打印 sha256 并 `gh release upload` |
| `Casks/sit-monitor.rb` | 下载签名 DMG、装 .app、软链 CLI、卸载清理 | 新建 |
| `Formula/sit-monitor.rb` | — | 删除 |
| `tray.py` | 托盘菜单 | 新增「开机自启」开关 |
| `__main__.py:179-195` | 单实例锁 | 改掉硬编码的 `homebrew.mxcl.sit-monitor.plist` |

`SitMonitor.spec` 的版本号硬编码不是洁癖问题。`version.py:4` 注释自己记着：
*"v1.5.3 发版漏改后者 → 运行中报 1.5.2、磁盘是 1.5.3 → app 反复弹"*。
同一个坑咬过一次，`/Applications` 里那个 1.5.2 的废 .app 正是它的产物。

### 5.2 发布流程

```
改代码 → 升 pyproject 版本 → git tag
  → 本机 build_signed.sh（改造后，SKIP_NOTARIZE=1）:
      build_app.sh (PyInstaller)
      → codesign --options runtime --entitlements build-resources/entitlements.plist
                 --sign "Developer ID Application: Benjia Zou (Z7GYVJPHBQ)"
                 # 逐个 .so/.dylib 由内向外（脚本现有逻辑，保留）
      → verify（见第 7 节）
      → build_dmg.sh
      → gh release upload
      → 打印 sha256
  → sha256 填进 Casks/sit-monitor.rb，推 tap
  → brew upgrade --cask
```

签名私钥一步不出本机。

CI：Windows job 不动。macOS job 降级为「只构建不签名」的编译烟雾测试，
**不再上传 release asset** —— 避免再出现 adhoc 包冒充正式版。

`build-resources/entitlements.plist` 已就位且正确：
`allow-unsigned-executable-memory`、`disable-library-validation`、
`device.camera`、`device.audio-input`。

### 5.3 自启承载

托盘开关写 `~/Library/LaunchAgents/com.zoubenjia.sitmonitor.plist`：

```
ProgramArguments = [/Applications/SitMonitor.app/Contents/MacOS/SitMonitor, --tray]
LimitLoadToSessionType = Aqua
```

直接指 bundle 内可执行文件，TCC 依然归属 bundle，不需要绕 `open -a`。

`LimitLoadToSessionType = Aqua` 沿用现有 formula 的做法 —— 原注释说明这是
菜单栏图标可见的必要条件。

## 5.4 数据目录与模型文件的连续性

无需新增任何搬运逻辑 —— `paths.py` 已经正确处理 bundle 模式：

- 模型：`SitMonitor.spec:12-13` 把两个 `.task` 打进 bundle 的 `models/`，
  `paths.py:40-47` 在 `is_bundled()` 为真时从 `sys._MEIPASS/models/` 读
- 可写数据：`paths.py:27-30` 打包模式默认 `~/Library/Application Support/SitMonitor/`

而 formula wrapper 的 `SITMONITOR_DATA_DIR` 默认值**正是同一个路径**，
所以**迁移后历史数据自动延续，无需导出导入**。
（2026-09-08 曾因 Cellar 存数据被 `brew cleanup` 删除而丢过一次历史，
靠 APFS 本地快照救回 —— 本设计不重蹈：数据从来不在 Cellar 里。）

连带简化：`sit-monitor-setup-data` 与 `sit-monitor-service` 两个 wrapper 脚本
随 formula 一起消失，不需要在 Cask 里找替代 —— 前者的职责被 bundle 内置模型取代，
后者被托盘开关取代。

## 6. 风险

### 6.1 公证缺失 + Gatekeeper quarantine（最大真风险）

从本机 `dist/` 直接装不带 `com.apple.quarantine`。但 **Cask 从 GitHub 下载会带
quarantine**，而包未公证，Gatekeeper 将拒绝启动。

**决定（2026-10-22 实测修正）：** 原计划写的 `--no-quarantine` 在 Homebrew 7 已被移除
（7.0.10 实测报 `Error: invalid option: --no-quarantine`），隔离属性现在无条件施加
（`cask/download.rb:254` → `Quarantine.cask!`，无跳过路径）。

改为安装后执行一次 `xattr -dr com.apple.quarantine /Applications/SitMonitor.app`。
**这比原方案更好**：`brew upgrade --cask` 会延续"未隔离"状态并校验签名身份未变
（`cask/upgrade.rb` 的 `quarantine_release_decision` 配合 `old_unquarantined`），
所以只需做一次，后续升级不再要求重做 —— 而这正依赖签名身份稳定，即本设计的产物。

彻底干净的终局是去 Apple 开发者后台签掉过期协议、修好公证 —— 独立事项，
不卡本次，单独记待办。

### 6.2 AMFI 杀进程

`Formula/sit-monitor.rb` 的注释记录过：brew 对 wheel 里 dylib 做 relocation
破坏 adhoc 签名 → AMFI 拒绝加载 → 一 import 就 SIGKILL（`launchctl status=-9`），
表现为菜单栏图标反复闪退。2026-09-08 实测确认需重签全部约 97 个依赖库。

走 Cask 装预构建包，brew 完全不碰二进制，该故障模式理论上消失。
但 PyInstaller 自身也会改 dylib 的 `install_name`，所以 `build_signed.sh` 的验证
**必须真跑一次 app 并确认姿势检测线程活着**，不能只看 `codesign --verify` 通过。

### 6.3 迁移期双实例

旧 brew agent 与新 .app 可能同时抢锁。迁移步骤先停旧 agent 再装新的；
`__main__.py` 的锁逻辑同时识别新旧两个 label，检测到旧 brew label 时提示清理。

## 7. 测试策略

**B（TDD）**
- `_detect_browser` 对 mock 的 CGWindowList 返回值做单测
- 断言 `_detect_browser` 不再调用 `subprocess`
- 源码回归测试：grep 默认路径上不得出现 `System Events`
- `media_pause_firefox_keystroke` 默认 false 时不发按键

**A（build_signed.sh 内建验证闸）**
- `codesign --verify --strict --deep`
- `spctl -a -vv`（预期报 notarization 缺失，但签名有效）
- 实跑 app 60 秒，确认无 SIGKILL、姿势检测线程存活
- 确认 TCC 出现 `com.zoubenjia.sitmonitor` 行

**端到端**
- `brew reinstall python@3.12` 后不弹窗（第 2 节判据）

## 8. 一次性迁移清理

1. 停旧 LaunchAgent（`homebrew.mxcl.sit-monitor`）
2. `brew uninstall sit-monitor`
3. 删 `/Applications/SitMonitor.app`（stale adhoc 1.5.2，189M）
4. 装 cask，然后一次 `xattr -dr com.apple.quarantine`
5. 托盘里开启开机自启
6. 授权一次 Camera

TCC 里那 11 条 python3.12 残留行：`tccutil` 不支持按路径删单条，只能整个
service 重置。**留着不管** —— 路径已不存在，是惰性垃圾，不影响新 bundle 授权。

## 9. 范围外

- 修复 Apple 开发者协议 / 公证（单独待办，见 6.1）
- Windows 侧打包（`SitMonitor_win.spec` / CI windows job 不动）
- 仓库里 70+ 个 `CLAUDE.md.backup.*` 的清理（无关）
