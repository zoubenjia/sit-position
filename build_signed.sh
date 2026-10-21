#!/usr/bin/env bash
# 构建、签名、(可选)公证 SitMonitor.app 并生成 DMG
set -euo pipefail
cd "$(dirname "$0")"

IDENTITY="Developer ID Application: Benjia Zou (Z7GYVJPHBQ)"
KEYCHAIN_PROFILE="SitMonitor"
ENTITLEMENTS="build-resources/entitlements.plist"
APP="dist/SitMonitor.app"
DMG="dist/SitMonitor.dmg"

echo "=== SitMonitor 签名构建 ==="

# 1. 构建 App（如果已有可跳过）
if [ "${SKIP_BUILD:-}" != "1" ]; then
    echo "[1/8] 构建 App..."
    bash build_app.sh
fi

if [ ! -d "$APP" ]; then
    echo "[!] $APP 不存在"
    exit 1
fi

# 2. 签名所有可执行内容（由内向外）
echo "[2/8] 代码签名..."

SIGN_COUNT=0
SIGN_FAIL=0

# 签名所有 .so .dylib 和 framework 里的二进制
while IFS= read -r -d '' f; do
    if codesign --force --options runtime --entitlements "$ENTITLEMENTS" --sign "$IDENTITY" --timestamp "$f" 2>/dev/null; then
        SIGN_COUNT=$((SIGN_COUNT + 1))
    else
        SIGN_FAIL=$((SIGN_FAIL + 1))
    fi
    if [ $((SIGN_COUNT % 50)) -eq 0 ] && [ $SIGN_COUNT -gt 0 ]; then
        echo "    已签名 $SIGN_COUNT 个..."
    fi
done < <(find "$APP/Contents" -type f \( -name "*.so" -o -name "*.dylib" -o -name "Python" -o -name "python*" \) -print0 2>/dev/null)

# 签名所有 .framework bundles
while IFS= read -r -d '' fw; do
    codesign --force --options runtime --entitlements "$ENTITLEMENTS" --sign "$IDENTITY" --timestamp "$fw" 2>/dev/null && SIGN_COUNT=$((SIGN_COUNT + 1)) || true
done < <(find "$APP/Contents" -type d -name "*.framework" -print0 2>/dev/null)

echo "    已签名 $SIGN_COUNT 个内部组件 (跳过 $SIGN_FAIL)"

# 签名主 app bundle
codesign --force --options runtime --entitlements "$ENTITLEMENTS" --sign "$IDENTITY" --timestamp "$APP"
echo "    App bundle 签名完成 ✓"

# 验证
codesign --verify --strict "$APP" 2>&1
echo "    签名验证通过 ✓"

# 3. 验证闸：签名严格校验 + Developer ID 身份 + 实跑 60 秒
echo "[3/8] 验证闸..."

echo "[verify] 签名校验..."
codesign --verify --strict --deep --verbose=2 "$APP" || { echo "[!] 签名校验失败"; exit 1; }

# 必须是 Developer ID，不能是 adhoc —— adhoc 的 TCC 授权按 cdhash 记，
# 每次重建就失效，等于没解决问题。
if codesign -dv "$APP" 2>&1 | grep -q "Signature=adhoc"; then
    echo "[!] 产物是 adhoc 签名，TCC 授权不会稳定。检查 IDENTITY 是否生效。"
    exit 1
fi

echo "[verify] Gatekeeper 评估（预期报 notarization 缺失，签名本身须有效）..."
spctl -a -vv "$APP" 2>&1 | sed 's/^/        /' || true

echo "[verify] 实跑 60 秒，确认 AMFI 没杀进程、姿势检测线程活着..."
# 用隔离的 TMPDIR：单实例锁走 tempfile.gettempdir()，而 macOS 上那是 $TMPDIR
# (/var/folders/.../T/) 而非 /tmp。若沿用默认 TMPDIR，已在运行的那个实例(迁移前是
# brew 版)会持锁，新进程立刻 print("sit_monitor 已在运行") 并 **sys.exit(0)**，
# 闸门会误判为"进程死亡 → 疑似 AMFI"，白查一轮签名。
VERIFY_TMP=$(mktemp -d)
VERIFY_LOG="$VERIFY_TMP/run.log"
TMPDIR="$VERIFY_TMP" "$APP/Contents/MacOS/SitMonitor" --tray >"$VERIFY_LOG" 2>&1 &
RUN_PID=$!
sleep 60
if kill -0 "$RUN_PID" 2>/dev/null; then
    kill "$RUN_PID" 2>/dev/null || true
    echo "[verify] 实跑通过（存活 60s）。"
else
    # 注意：在 set -e 下，`wait "$RUN_PID"` 本身以非零退出码返回时会直接终止脚本，
    # 后面的 `RC=$?` 永远读不到——下面的运行日志、SIGKILL/AMFI 提示、单实例锁提示
    # 全部打不出来，闸门形同虚设。写成 `RC=0; wait ... || RC=$?` 让非零状态被
    # `||` 吞掉，不触发 -e，RC 才能拿到真实退出码。
    RC=0
    wait "$RUN_PID" 2>/dev/null || RC=$?
    echo "[!] 进程在 60 秒内退出，退出码 $RC"
    echo "--- 运行日志 ---"; cat "$VERIFY_LOG"; echo "--- 日志结束 ---"
    case "$RC" in
      137)
        # $? 取值范围是 0-255，不会是负数，"-9" 分支永远走不到，故不留。
        echo "[!] SIGKILL —— 极可能是 AMFI 拒载。检查是否所有 .so/.dylib 都重签了"
        echo "    (2026-09-08 实测需重签 cv2/.dylibs/ 下约 97 个库，只签主 .so 无效)"
        exit 1 ;;
      0)
        if grep -q "已在运行" "$VERIFY_LOG"; then
            echo "[!] 闸门不确定：撞上了单实例锁（TMPDIR 隔离没生效？）"
            echo "    请先停掉正在运行的实例再重跑，不要据此判断签名有问题"
        else
            echo "[!] 干净退出但不该退出——读上面日志"
        fi
        exit 1 ;;
      *)
        echo "[!] 非预期退出码，读上面日志判断"
        exit 1 ;;
    esac
fi

# 4. 生成 DMG
echo "[4/8] 生成 DMG..."
rm -rf dist/dmg-staging "$DMG"
mkdir -p dist/dmg-staging
cp -R "$APP" dist/dmg-staging/
ln -s /Applications dist/dmg-staging/Applications
hdiutil create -volname "SitMonitor" \
    -srcfolder dist/dmg-staging \
    -ov -format UDZO \
    "$DMG"
rm -rf dist/dmg-staging

# 5. 签名 DMG
echo "[5/8] 签名 DMG..."
codesign --force --sign "$IDENTITY" --timestamp "$DMG"

# 6. 公证（默认跳过：Apple 开发者协议已过期）
if [ "${SKIP_NOTARIZE:-1}" = "1" ]; then
    echo "[6/8] 公证..."
    echo "[skip] 跳过公证（Apple 开发者协议过期：403 A required agreement is missing）"
    echo "       签名有效即满足 TCC 需求；Cask 安装后需一次性执行"
    echo "       xattr -dr com.apple.quarantine /Applications/SitMonitor.app"
else
    echo "[7/8] 提交公证（可能需要几分钟）..."
    xcrun notarytool submit "$DMG" \
        --keychain-profile "$KEYCHAIN_PROFILE" \
        --wait

    echo "[8/8] Staple 公证票据..."
    xcrun stapler staple "$DMG"
fi

# 发布用的文件名必须是 SitMonitor-macOS.dmg —— 从 v1.5.2 起每个 Release 的资产都叫
# 这个名字，Cask 的 url 和 updater.py 的下载链接都依赖它。而上面产出的是
# dist/SitMonitor.dmg，两者不一致，必须在此改名，否则 Cask 的 url 404。
RELEASE_DMG="dist/SitMonitor-macOS.dmg"
mv -f "$DMG" "$RELEASE_DMG"

SHA=$(shasum -a 256 "$RELEASE_DMG" | awk '{print $1}')
VER=$(python3 -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
echo
echo "=== 构建完成 ==="
echo "DMG:     $RELEASE_DMG"
echo "版本:    $VER"
echo "sha256:  $SHA"
echo
echo "下一步（手工，确认无误后执行）："
echo "  gh release upload v$VER $RELEASE_DMG --clobber"
echo "  然后把 sha256 填进 tap 的 Casks/sit-monitor.rb"
