"""屏幕边缘泛红提示（macOS）：比通知横幅更难忽略，但不抢焦点、不挡点击。

只能在主线程调用（AppKit）；core 线程通过 PostureMonitor.pop_nudge() 交给 tray。
"""

import logging

log = logging.getLogger(__name__)

EDGE = 18.0            # 泛红边宽度（pt）
DURATION = 3.5         # 显示多久后淡出关闭

_windows = []          # [(window, 过期时刻)]，持有引用防回收
_view_cls = None       # ObjC 类只能注册一次，重复定义会抛 objc.error


def _edge_view_class(NSView, NSColor, NSGradient):
    global _view_cls
    if _view_cls is not None:
        return _view_cls

    class SitMonitorEdgeView(NSView):
        color = (1.0, 0.25, 0.2)

        def drawRect_(self, rect):
            r, g, b = self.color
            bounds = self.bounds()
            w, h = bounds.size.width, bounds.size.height
            strong = NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, 0.75)
            clear = NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, 0.0)
            grad = NSGradient.alloc().initWithStartingColor_endingColor_(strong, clear)
            # 四条边各画一条朝内渐隐的带
            grad.drawInRect_angle_(((0, h - EDGE), (w, EDGE)), 270)   # 上
            grad.drawInRect_angle_(((0, 0), (w, EDGE)), 90)           # 下
            grad.drawInRect_angle_(((0, 0), (EDGE, h)), 0)            # 左
            grad.drawInRect_angle_(((w - EDGE, 0), (EDGE, h)), 180)   # 右

    _view_cls = SitMonitorEdgeView
    return _view_cls


def sweep(now):
    """关掉已过期的窗口。关闭 NSTimer 在系统睡眠后可能不触发，tray 每 tick 调一次兜底。"""
    for item in list(_windows):
        win, expires = item
        if now >= expires:
            try:
                win.orderOut_(None)
            except Exception:
                pass
            _windows.remove(item)


def show_edge_glow(duration=DURATION):
    try:
        import time
        from AppKit import (
            NSWindow, NSView, NSScreen, NSColor, NSGradient,
            NSBackingStoreBuffered, NSStatusWindowLevel,
        )
        from Foundation import NSTimer, NSRunLoop, NSRunLoopCommonModes
    except Exception:
        log.debug("nudge: AppKit 不可用", exc_info=True)
        return False

    view_cls = _edge_view_class(NSView, NSColor, NSGradient)
    created = []
    for screen in NSScreen.screens():
        frame = screen.frame()
        win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame, 0, NSBackingStoreBuffered, False)
        win.setOpaque_(False)
        win.setBackgroundColor_(NSColor.clearColor())
        win.setIgnoresMouseEvents_(True)
        win.setLevel_(NSStatusWindowLevel)
        win.setHasShadow_(False)
        # 所有桌面空间 + 全屏 app 之上都显示
        win.setCollectionBehavior_((1 << 0) | (1 << 8))
        view = view_cls.alloc().initWithFrame_(((0, 0), frame.size))
        win.setContentView_(view)
        win.orderFrontRegardless()
        created.append(win)

    expires = time.time() + duration
    # 不用 animator() 淡入：菜单栏 app 里少碰 Core Animation，排查图标卡住时先排除它
    for win in created:
        _windows.append((win, expires))

    # 加到 CommonModes：任何模态框（含系统弹窗）期间默认模式定时器不触发，红边会一直留着
    timer = NSTimer.timerWithTimeInterval_repeats_block_(
        duration, False, lambda _t: sweep(time.time() + 0.01))
    NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)
    return True


if __name__ == "__main__":
    # 手动目测：python -m sit_monitor.nudge
    from AppKit import NSApplication
    from Foundation import NSRunLoop, NSDate
    NSApplication.sharedApplication()
    show_edge_glow()
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(DURATION + 0.5))
