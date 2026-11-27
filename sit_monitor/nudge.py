"""屏幕边缘泛红提示（macOS）：比通知横幅更难忽略，但不抢焦点、不挡点击。

只能在主线程调用（AppKit）；core 线程通过 PostureMonitor.pop_nudge() 交给 tray。
"""

import logging

log = logging.getLogger(__name__)

EDGE = 18.0            # 泛红边宽度（pt）
DURATION = 3.5         # 显示多久后淡出关闭

_windows = []          # 持有引用，防止被回收


def show_edge_glow(duration=DURATION, color=(1.0, 0.25, 0.2)):
    try:
        import objc
        from AppKit import (
            NSWindow, NSView, NSScreen, NSColor, NSBezierPath, NSGradient,
            NSBackingStoreBuffered, NSStatusWindowLevel, NSAnimationContext,
        )
        from Foundation import NSTimer, NSObject
    except Exception:
        log.debug("nudge: AppKit 不可用", exc_info=True)
        return False

    r, g, b = color

    class _EdgeView(NSView):
        def drawRect_(self, rect):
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
        view = _EdgeView.alloc().initWithFrame_(((0, 0), frame.size))
        win.setContentView_(view)
        win.setAlphaValue_(0.0)
        win.orderFrontRegardless()
        created.append(win)

    for win in created:
        win.animator().setAlphaValue_(1.0)
    _windows.extend(created)

    def _close(_timer):
        for win in created:
            try:
                win.orderOut_(None)
            except Exception:
                pass
            if win in _windows:
                _windows.remove(win)

    NSTimer.scheduledTimerWithTimeInterval_repeats_block_(duration, False, _close)
    return True


if __name__ == "__main__":
    # 手动目测：python -m sit_monitor.nudge
    from AppKit import NSApplication
    from Foundation import NSRunLoop, NSDate
    NSApplication.sharedApplication()
    show_edge_glow()
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(DURATION + 0.5))
