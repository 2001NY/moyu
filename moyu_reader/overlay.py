"""Pillow rendering and the Windows layered-text overlay."""

import ctypes
import os
import tkinter as tk
import unicodedata

try:
    from PIL import Image, ImageDraw, ImageFont, ImageChops
    _PIL_OK = True
except Exception:
    _PIL_OK = False

from .win32 import (
    _AC_SRC_ALPHA, _BITMAPINFOHEADER, _BLENDFUNCTION, _GW_OWNER,
    _GWL_EXSTYLE, _GWLP_HWNDPARENT, _GWLP_WNDPROC, _POINT, _RECT, _SIZE,
    _SWP_FRAMECHANGED, _SWP_NOACTIVATE, _SWP_NOZORDER, _ULW_ALPHA,
    _WM_MOUSEWHEEL, _WNDPROC, _WS_EX_LAYERED, _gdi32, _kernel32, _user32,
)

# 只调整 Z-order，不移动、不缩放、也不抢焦点。
_SWP_ORDER_ONLY = 0x0001 | 0x0002 | _SWP_NOACTIVATE


class OverlayMixin:
    """Transparent text rendering and Win32 window integration."""

    def _schedule_overlay_sync(self, _event=None):
        """把连续的布局事件合并成一次空闲期同步。"""
        if self._closing or self._overlay_sync_job is not None:
            return
        try:
            self._overlay_sync_job = self.root.after_idle(self._sync_text_overlay)
        except tk.TclError:
            self._overlay_sync_job = None

    def _sync_text_overlay(self, force=False):
        """把文字浮层窗口对齐到主窗阅读区（_read_area）并重绘。
        浮层是独立窗口：主窗口移动/缩放/布局变化时都要重新对齐；
        宽度变化、或窗口变高到超出已渲位图时需重渲，否则只按新位置重新 blit。"""
        self._overlay_sync_job = None
        if self._closing:
            return
        w = self._read_area.winfo_width()
        h = self._read_area.winfo_height()
        if w <= 1 or h <= 1:
            return
        x = self._read_area.winfo_rootx()
        y = self._read_area.winfo_rooty()
        target = (x, y, w, h)
        if not force and target == self._overlay_target and self._ov_img is not None:
            return
        self._overlay_target = target
        self._ov_x, self._ov_y = x, y
        self._ov_w, self._ov_h = w, h
        self._ensure_overlay_owned_by_root()
        self._position_overlay_window(x, y, w, h)
        if self._ov_img is None or w != self._ov_src_w or h > self._ov_src_h:
            self._render_overlay()
        self._blit_overlay()
        # 正文为主窗的 owned window；工具面板打开时仍将其保持在正文之上。
        self._raise_reader_layers()

    def _top_level_hwnd(self, window):
        """返回 Tk 窗口最外层 HWND，而不是受父窗裁剪的 TkChild。"""
        if _user32 is None:
            return 0
        child = int(window.winfo_id())
        parent = _user32.GetParent(child)
        return int(parent or child)

    def _overlay_wrapper_hwnd(self):
        """Tk 在 Windows 上把 Toplevel 包在 TkTopLevel 中；winfo_id() 是
        受父窗口裁剪的 TkChild。移动/缩放必须作用于外层 TkTopLevel。"""
        return self._top_level_hwnd(self._text_win)

    def _detach_overlay_owner(self):
        """在主窗切换边框、重建外层 HWND 之前解除 owner，避免正文被系统销毁。"""
        if _user32 is None:
            return
        try:
            overlay = int(self._overlay_wrapper_hwnd())
            if overlay and _user32.IsWindow(overlay):
                _user32.SetWindowLongPtrW(
                    overlay, _GWLP_HWNDPARENT, ctypes.c_void_p(0),
                )
        except Exception as e:
            self._dbg("detach overlay owner exception %r" % e)

    def _ensure_overlay_owned_by_root(self):
        """把正文窗口设为原生 owned window，使最小化与恢复由 Windows 原子处理。"""
        if _user32 is None:
            return
        try:
            overlay = int(self._overlay_wrapper_hwnd())
            owner = int(self._top_level_hwnd(self.root))
            if not overlay or not owner:
                return
            current = int(_user32.GetWindow(overlay, _GW_OWNER) or 0)
            if current == owner:
                return
            _user32.SetWindowLongPtrW(
                overlay, _GWLP_HWNDPARENT, ctypes.c_void_p(owner),
            )
        except Exception as e:
            self._dbg("set overlay owner exception %r" % e)

    def _position_overlay_window(self, x, y, w, h):
        """同步外层窗口矩形，内部的 TkChild 再按相对坐标做 ULW 合成。"""
        if _user32 is None:
            return
        try:
            wrapper = self._overlay_wrapper_hwnd()
            if not wrapper:
                return
            _user32.SetWindowPos(
                wrapper, 0, int(x), int(y), int(w), int(h),
                _SWP_NOACTIVATE | _SWP_NOZORDER,
            )
        except Exception as e:
            self._dbg("position overlay exception %r" % e)

    def _view_h(self):
        """正文可视高度 = 浮层高 - 标题带高。"""
        return max(1, self._ov_h - self._title_h)

    def _font_px(self, size):
        """tk 字号是「点」，Pillow 字号是「像素」；按 96DPI 换算（点×4/3）保持观感一致。"""
        return max(8, int(round(size * 4 / 3)))

    def _font_path(self, family):
        fn = self.FONT_FILES.get(family, "msyh.ttc")
        p = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", fn)
        if not os.path.exists(p):
            p = os.path.join(r"C:\Windows\Fonts", "msyh.ttc")
        return p

    def _get_font(self):
        px = self._font_px(self.var_font_size.get())
        key = (self.var_font_family.get(), px)
        f = self._font_cache.get(key)
        if f is None:
            try:
                f = ImageFont.truetype(self._font_path(key[0]), px)
            except Exception:
                f = ImageFont.load_default()
            self._font_cache[key] = f
        return f

    def _get_fallback_fonts(self):
        px = self._font_px(self.var_font_size.get())
        key = ("__fallbacks__", px)
        fonts = self._font_cache.get(key)
        if fonts is not None:
            return fonts

        fonts = []
        font_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        primary_path = os.path.normcase(self._font_path(self.var_font_family.get()))
        if self._web_font_path and os.path.exists(self._web_font_path):
            try:
                fonts.append(ImageFont.truetype(self._web_font_path, px))
            except Exception:
                pass
        for filename in self.FALLBACK_FONT_FILES:
            path = os.path.join(font_dir, filename)
            if not os.path.exists(path) or os.path.normcase(path) == primary_path:
                continue
            try:
                fonts.append(ImageFont.truetype(path, px))
            except Exception:
                continue
        self._font_cache[key] = fonts
        return fonts

    def _get_companion_fonts(self):
        px = self._font_px(self.var_font_size.get())
        key = ("__companions__", px)
        fonts = self._font_cache.get(key)
        if fonts is not None:
            return fonts
        fonts = []
        for path in self._web_text_font_paths:
            if not path or not os.path.exists(path):
                continue
            try:
                fonts.append(ImageFont.truetype(path, px))
            except Exception:
                continue
        self._font_cache[key] = fonts
        return fonts

    def _set_web_font(self, font_path, text_font_paths=None):
        font_path = font_path if font_path and os.path.exists(font_path) else None
        text_font_paths = [
            path for path in (text_font_paths or [])
            if path and os.path.exists(path)
        ]
        if (font_path == self._web_font_path
                and text_font_paths == self._web_text_font_paths):
            return
        self._web_font_path = font_path
        self._web_text_font_paths = text_font_paths
        self._font_cache.clear()
        self._glyph_font_cache.clear()
        self._font_support_cache.clear()
        self._font_missing_cache.clear()
        self._glyph_width_cache.clear()

    def _font_supports_char(self, font, char):
        codepoint = ord(char)
        if char.isspace():
            return True
        if (unicodedata.category(char) in {"Cc", "Cf", "Cs", "Cn"}
                or char in "\ufffd\u25a0\u25a1\u2610"):
            return False
        key = (id(font), codepoint)
        if key in self._font_support_cache:
            return self._font_support_cache[key]
        try:
            missing = self._font_missing_cache.get(id(font))
            if missing is None:
                missing = bytes(font.getmask(chr(0x10FFFF)))
                self._font_missing_cache[id(font)] = missing
            supported = bytes(font.getmask(char)) != missing
        except Exception:
            supported = False
        self._font_support_cache[key] = supported
        return supported

    def _font_for_char(self, char, primary):
        key = (id(primary), ord(char))
        if key in self._glyph_font_cache:
            return self._glyph_font_cache[key] or None
        for font in self._get_companion_fonts():
            if self._font_supports_char(font, char):
                self._glyph_font_cache[key] = font
                return font
        if self._font_supports_char(primary, char):
            self._glyph_font_cache[key] = primary
            return primary
        for font in self._get_fallback_fonts():
            if self._font_supports_char(font, char):
                self._glyph_font_cache[key] = font
                return font
        self._glyph_font_cache[key] = False
        return None

    def _font_advance(self, char, font):
        key = (id(font), ord(char))
        width = self._glyph_width_cache.get(key)
        if width is None:
            width = font.getlength(char)
            self._glyph_width_cache[key] = width
        return width

    def _measure_text_width(self, text, primary):
        width = 0.0
        for char in text:
            font = self._font_for_char(char, primary)
            if font is not None:
                width += self._font_advance(char, font)
        return width

    def _draw_text_with_fallback(self, draw, xy, text, primary, fill):
        """按字符选择支持的字体；所有字体都不支持的占位符直接跳过。"""
        x, y = xy
        run = []
        run_font = None
        for char in text:
            font = self._font_for_char(char, primary)
            if font is None:
                continue
            if run_font is not None and font is not run_font:
                chunk = "".join(run)
                draw.text((x, y), chunk, font=run_font, fill=fill)
                x += run_font.getlength(chunk)
                run = []
            run.append(char)
            run_font = font
        if run and run_font is not None:
            draw.text((x, y), "".join(run), font=run_font, fill=fill)

    def _line_h(self):
        if not _PIL_OK:
            return 20
        font = self._get_font()
        ascent, descent = font.getmetrics()
        return ascent + descent + self.var_line_spacing.get()

    def _get_title_font(self):
        """章节标题字体：雅黑 Bold 加大一号（缺失回退正文字体）。"""
        px = self._font_px(self.var_font_size.get()) + 6
        key = ("__title__", px)
        f = self._font_cache.get(key)
        if f is None:
            bold = os.path.join(r"C:\Windows\Fonts", "msyhbd.ttc")
            path = bold if os.path.exists(bold) else self._font_path(self.var_font_family.get())
            try:
                f = ImageFont.truetype(path, px)
            except Exception:
                f = self._get_font()
            self._font_cache[key] = f
        return f

    def _layout_title(self):
        """标题带高度（标题固定在浮层顶部，不随正文滚动；无标题则为 0）。"""
        if not self._title:
            return 0
        a, d = self._get_title_font().getmetrics()
        return a + d + 16

    def _render_overlay(self):
        """把当前正文排版渲染成一张高位图（宽=浮层宽，高=内容高且≥浮层高）。
        文字用当前模式前景色、全 alpha；字体透明度不烘焙，blit 时用 SourceConstantAlpha
        叠加。滚动只改裁切偏移、不重渲，故顺滑。标题带由 _blit_overlay 单独绘制。"""
        if not _PIL_OK or self._ov_w <= 0:
            return
        w = max(self._ov_w, 1)
        font = self._get_font()
        fg = self.FISH_FG if self._transparent_bg else self.LIGHT_FG
        color = (int(fg[1:3], 16), int(fg[3:5], 16), int(fg[5:7], 16), 255)
        spacing = self.var_line_spacing.get()
        ascent, descent = font.getmetrics()
        line_h = ascent + descent + spacing
        pad_x = self.READ_PAD_X
        pad_top = self.READ_PAD_TOP
        pad_bottom = self.READ_PAD_BOTTOM
        avail = max(20, w - pad_x * 2)
        # 排版：先按原换行分段，再按宽度逐字换行（中文无空格）
        lines = []
        for para in self._content.split("\n"):
            para = para.strip()
            if not para:
                lines.append("")
                continue
            indent = "    "  # 子集字体通常不含全角空格，使用等宽普通空格避免方框
            cur = indent
            cur_width = self._measure_text_width(cur, font)
            for ch in para:
                char_font = self._font_for_char(ch, font)
                if char_font is None:
                    continue
                advance = self._font_advance(ch, char_font)
                if cur != indent and cur_width + advance > avail:
                    lines.append(cur)
                    cur = ch
                    cur_width = advance
                else:
                    cur += ch
                    cur_width += advance
            lines.append(cur)
        self._title_h = self._layout_title()
        content_h = pad_top + len(lines) * line_h + pad_bottom
        src_h = max(int(content_h), self._ov_h, 1)
        img = Image.new("RGBA", (w, int(src_h)), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        y = float(pad_top)
        for ln in lines:
            if ln:
                self._draw_text_with_fallback(
                    draw, (pad_x, y), ln, font, color
                )
            y += line_h
        self._content_h = content_h
        self._ov_src_w, self._ov_src_h = w, int(src_h)
        self._scroll = max(0, min(self._scroll, max(0, content_h - self._view_h())))
        self._ov_img = img
        self._update_scrollbar()

    def _ov_set_bitmap(self, img):
        """把 Pillow RGBA 图转成 32 位预乘 BGRA DIB，存入兼容 DC 供 UpdateLayeredWindow 用。"""
        if _user32 is None or _gdi32 is None:
            return
        w, h = img.size
        r, g, b, a = img.split()
        rp = ImageChops.multiply(r, a)
        gp = ImageChops.multiply(g, a)
        bp = ImageChops.multiply(b, a)
        bgra = Image.merge("RGBA", (bp, gp, rp, a))   # 波段顺序 B,G,R,A
        pixels = bgra.tobytes()
        if (self._ov_hdc and self._ov_dib_ptr
                and getattr(self, "_ov_bmp_w", 0) == w
                and getattr(self, "_ov_bmp_h", 0) == h):
            ctypes.memmove(self._ov_dib_ptr, pixels, len(pixels))
            return

        # 释放顺序不能反：位图仍被 DC 选中时 DeleteObject 会失败并泄漏 GDI 句柄。
        if self._ov_hdc:
            _gdi32.DeleteDC(self._ov_hdc)
        if self._ov_hbm:
            _gdi32.DeleteObject(self._ov_hbm)
        self._ov_hdc = None
        self._ov_hbm = None
        self._ov_dib_ptr = None

        bi = _BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h                 # 自上而下
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0             # BI_RGB
        ppv = ctypes.c_void_p()
        hdc_screen = _user32.GetDC(None)
        hbm = _gdi32.CreateDIBSection(hdc_screen, ctypes.byref(bi), 0, ctypes.byref(ppv), None, 0)
        if not hbm:
            _user32.ReleaseDC(None, hdc_screen)
            return
        ctypes.memmove(ppv, pixels, len(pixels))
        hdc = _gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc:
            _gdi32.DeleteObject(hbm)
            _user32.ReleaseDC(None, hdc_screen)
            return
        _gdi32.SelectObject(hdc, hbm)
        _user32.ReleaseDC(None, hdc_screen)
        self._ov_hbm = hbm
        self._ov_hdc = hdc
        self._ov_dib_ptr = ppv
        self._ov_bmp_w, self._ov_bmp_h = w, h

    def _dbg(self, msg):
        if not self.DEBUG_LAYERED:
            return
        try:
            with open(self._DBG_PATH, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            pass

    def _dbg_dump_overlay(self, reason):
        """把真实机器上浮层的关键状态写进调试日志（ULW 不显示时定位用）。"""
        if not self.DEBUG_LAYERED or _user32 is None:
            return
        try:
            oh = self._text_win.winfo_id()
            rh = self.root.winfo_id()

            def rc(h):
                r = _RECT()
                _user32.GetWindowRect(h, ctypes.byref(r))
                return (r.left, r.top, r.right - r.left, r.bottom - r.top)
            ex = _user32.GetWindowLongPtrW(oh, _GWL_EXSTYLE)
            owner = _user32.GetWindow(oh, _GW_OWNER)
            vis = _user32.IsWindowVisible(oh)
            self._dbg(
                "[%s] ov=%s root=%s | ov_rect=%s root_rect=%s | layered=%s owner==root=%s vis=%s | "
                "ov_w=%s ov_h=%s x=%s y=%s scroll=%s content_h=%s text_op=%s hdc=%s" % (
                    reason, oh, rh, rc(oh), rc(rh), bool(ex & _WS_EX_LAYERED), owner == rh, vis,
                    self._ov_w, self._ov_h, self._ov_x, self._ov_y, self._scroll,
                    self._content_h, self._text_opacity, self._ov_hdc is not None))
        except Exception as e:
            self._dbg("[%s] dump error %r" % (reason, e))

    def _blit_overlay(self):
        """合成「标题带（固定顶部）+ 正文可视切片」为位图，经 UpdateLayeredWindow 显示。
        字体透明度用 SourceConstantAlpha 叠加（不重渲，拖透明度滑块也顺滑）。
        ⚠️ 本方法必须在浮层已映射的状态下调用（ULW 约束，见 __init__ 注释）。"""
        if _user32 is None or self._ov_img is None or self._ov_w <= 0:
            return
        try:
            self._ensure_overlay_layered()
            w, h = int(self._ov_w), int(self._ov_h)
            th = self._title_h
            view_h = max(1, h - th)
            fg = self.FISH_FG if self._transparent_bg else self.LIGHT_FG
            color = (int(fg[1:3], 16), int(fg[3:5], 16), int(fg[5:7], 16), 255)
            disp = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            if self._title:
                self._draw_text_with_fallback(
                    ImageDraw.Draw(disp),
                    (self.READ_PAD_X, 6),
                    self._title,
                    self._get_title_font(),
                    color,
                )
            max_scroll = max(0, self._content_h - view_h)
            sc = max(0, min(int(self._scroll), max_scroll))
            disp.paste(self._ov_img.crop((0, sc, w, sc + view_h)), (0, th))
            self._ov_set_bitmap(disp)
            if not self._ov_hdc:
                self._dbg("blit: DIB 创建失败，跳过")
                return
            hwnd = self._text_win.winfo_id()
            hdc_screen = _user32.GetDC(None)
            # UpdateLayeredWindow 的目标是 TkChild；外层窗口已由
            # _position_overlay_window 定位，因此这里必须使用父窗口相对坐标 0,0。
            pt = _POINT(0, 0)
            sz = _SIZE(w, h)
            pt_src = _POINT(0, 0)
            alpha = int(round(max(0.0, min(100.0, self._text_opacity)) / 100.0 * 255))
            blend = _BLENDFUNCTION(0, 0, alpha, _AC_SRC_ALPHA)
            res = _user32.UpdateLayeredWindow(
                hwnd, hdc_screen, ctypes.byref(pt), ctypes.byref(sz),
                self._ov_hdc, ctypes.byref(pt_src), 0, ctypes.byref(blend), _ULW_ALPHA)
            err = _kernel32.GetLastError()
            _user32.ReleaseDC(None, hdc_screen)
            if self.DEBUG_LAYERED and self._dbg_blit_count < 12:
                self._dbg("blit#%s res=%s err=%s rect=(%s,%s,%s,%s) scroll=%s alpha=%s" % (
                    self._dbg_blit_count, res, err, self._ov_x, self._ov_y, w, h, sc, alpha))
                self._dbg_blit_count += 1
        except Exception as e:
            self._dbg("blit exception %r" % e)

    def _scroll_by(self, lines):
        if self._ov_img is None:
            return
        max_scroll = max(0, self._content_h - self._view_h())
        self._scroll = max(0, min(max_scroll, self._scroll + lines * self._line_h()))
        self._blit_overlay()
        self._update_scrollbar()

    def _on_scrollbar(self, *args):
        if self._ov_img is None:
            return
        max_scroll = max(0, self._content_h - self._view_h())
        cmd = args[0] if args else ""
        if cmd == "moveto":
            try:
                self._scroll = float(args[1]) * max_scroll
            except Exception:
                return
        elif cmd == "scroll":
            n = int(args[1])
            what = args[2] if len(args) > 2 else "units"
            page = max(1, self._view_h() // max(1, self._line_h()) - 1)
            self._scroll += n * (self._line_h() if what == "units" else page * self._line_h())
        self._scroll = max(0, min(max_scroll, self._scroll))
        self._blit_overlay()
        self._update_scrollbar()

    def _update_scrollbar(self):
        if self._ov_h <= 0 or self._content_h <= 0:
            return
        top = self._scroll / self._content_h
        bot = min(1.0, (self._scroll + self._view_h()) / self._content_h)
        try:
            self.scrollbar.set(top, bot)
        except Exception:
            pass

    def _set_opacity(self, pct: float):
        """设置窗口透明度（0-100，无极）：主窗口整窗 -alpha 真透明。
        文字在独立浮层中渲染，不随窗口透明度变化（两者互不影响）。"""
        pct = max(0.0, min(100.0, float(pct)))
        self._opacity = pct
        self._apply_window_opacity()
        self._schedule_overlay_raise()

    def _apply_window_opacity(self):
        """应用窗口透明度，并保持极简外壳与阅读纸张的层级。"""
        fish = self._transparent_bg
        reading_bg = self.FISH_BG if fish else self.LIGHT_BG
        shell_bg = self.FISH_BG if fish else self.WINDOW_BG
        toolbar_bg = self.FISH_BG if fish else self.TOOLBAR_BG

        self.root.attributes("-alpha", self._opacity / 100.0)
        self.root.configure(bg=shell_bg)
        self.toolbar.configure(bg=toolbar_bg)
        self.lbl_url.configure(
            bg=toolbar_bg,
            fg=self.FISH_FG if fish else self.ACCENT,
        )

        for widget in (self.text_frame, self._read_area):
            widget.configure(bg=reading_bg)
        self.text_frame.configure(
            highlightthickness=0 if fish else 1,
            highlightbackground=self.BORDER,
            highlightcolor=self.BORDER,
        )
        self.text_frame.pack_configure(
            padx=0 if fish else 20,
            pady=0 if fish else (12, 8),
        )

        for widget in (
            self.lbl_title, self.nav_bar, self.status_bar, self.lbl_page_info,
        ):
            widget.configure(bg=shell_bg)
        self.lbl_title.configure(fg=self.FISH_FG if fish else self.LIGHT_FG)
        self.status_bar.configure(fg=self.MUTED_FG)
        self.lbl_page_info.configure(fg=self.MUTED_FG)
    def _set_text_opacity(self, pct: float):
        """设置字体透明度（0-100，无极）：只改 UpdateLayeredWindow 的
        SourceConstantAlpha（不重渲），0% 文字完全隐形、100% 完全不透明。"""
        pct = max(0.0, min(100.0, float(pct)))
        self._text_opacity = pct
        self._blit_overlay()
        self._schedule_overlay_raise()

    def _raise_reader_layers(self, _event=None):
        """建立主窗、正文浮层、设置面板的正确层级。"""
        if self._closing:
            return
        try:
            if self._text_win.state() != "withdrawn":
                self._text_win.lift(self.root)
        except tk.TclError:
            pass
        self._ensure_overlay_owned_by_root()
        self._raise_reader_panel()

    def _raise_reader_panel(self, _event=None):
        """将当前打开的书架或透明度面板置于正文浮层之上。"""
        panel = None
        for attribute in ("_bookshelf_win", "_opacity_win"):
            candidate = getattr(self, attribute, None)
            if candidate is None:
                continue
            try:
                if candidate.winfo_exists() and candidate.winfo_viewable():
                    panel = candidate
                    break
            except tk.TclError:
                continue
        if panel is None:
            return
        try:
            panel.lift()
            self._order_overlay_below_panel(panel)
        except tk.TclError:
            pass

    def _raise_opacity_window(self, _event=None):
        """兼容旧调用：按当前实际打开的工具面板校正层级。"""
        self._raise_reader_panel()

    def _order_overlay_below_panel(self, dialog):
        """用 Win32 精确排出「面板 → 正文浮层 → 主窗」的 Z-order。"""
        if _user32 is None or self._closing:
            return
        try:
            if self._text_win.state() == "withdrawn":
                return
            overlay = self._overlay_wrapper_hwnd()
            dialog_hwnd = self._top_level_hwnd(dialog)
            if not overlay or not dialog_hwnd:
                return
            _user32.SetWindowPos(
                overlay, ctypes.c_void_p(dialog_hwnd),
                0, 0, 0, 0, _SWP_ORDER_ONLY,
            )
        except Exception as e:
            self._dbg("order overlay under panel exception %r" % e)

    def _raise_overlay(self):
        """主窗透明度变化可能改变浮层层级，重新校正整套窗口顺序。"""
        if self._closing or self._text_win.state() == "withdrawn":
            return
        self._raise_reader_layers()

    def _schedule_overlay_raise(self):
        """等 root alpha 的系统变更落地后，再到空闲期校正一次层级。"""
        if self._closing:
            return
        self._raise_overlay()
        if self._overlay_raise_job is not None:
            return
        try:
            self._overlay_raise_job = self.root.after_idle(self._finish_overlay_raise)
        except tk.TclError:
            pass

    def _finish_overlay_raise(self):
        self._overlay_raise_job = None
        self._raise_overlay()

    def _ensure_overlay_layered(self):
        """确保文字浮层具备 WS_EX_LAYERED 扩展样式（overrideredirect 切换 /
        窗口重建后该样式可能被重置，需要重新挂上）。"""
        if _user32 is None:
            return
        try:
            hwnd = self._text_win.winfo_id()
            ex = _user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE) or 0
            if not (ex & _WS_EX_LAYERED):
                _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex | _WS_EX_LAYERED)
                _user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, _SWP_FRAMECHANGED)
        except Exception:
            pass
        self._install_overlay_wheel_hooks()

    def _install_overlay_wheel_hooks(self):
        """在 Tk 的浮层外层和 TkChild 上截获轮滚消息。

        Tk 在 Windows 上不会把正文浮层收到的 WM_MOUSEWHEEL 转成
        <MouseWheel> 事件，因此必须在 Win32 层转发。回调只写线程安全队列，
        所有 Tk/GDI 操作仍由主线程的轮询处理。
        """
        if _user32 is None or _WNDPROC is None or self._closing:
            return
        if self._text_win.state() == "withdrawn":
            return
        try:
            child = int(self._text_win.winfo_id())
            wrapper = int(self._overlay_wrapper_hwnd())
            targets = [h for h in (wrapper, child) if h]

            # 去掉窗口句柄已变化或 WndProc 已被 Tk 重设的旧钩子。
            active = set()
            for entry in list(self._overlay_wheel_hooks):
                hwnd, old_proc, proc = entry
                proc_addr = ctypes.cast(proc, ctypes.c_void_p).value
                current = _user32.GetWindowLongPtrW(hwnd, _GWLP_WNDPROC)
                if hwnd in targets and _user32.IsWindow(hwnd) and current == proc_addr:
                    active.add(hwnd)
                    continue
                if _user32.IsWindow(hwnd) and current == proc_addr:
                    _user32.SetWindowLongPtrW(hwnd, _GWLP_WNDPROC, old_proc)
                self._overlay_wheel_hooks.remove(entry)

            for hwnd in targets:
                if hwnd in active:
                    continue
                old_proc = _user32.GetWindowLongPtrW(hwnd, _GWLP_WNDPROC)
                if not old_proc:
                    continue
                def proc(h, msg, wparam, lparam, _old=old_proc):
                    if msg == _WM_MOUSEWHEEL:
                        try:
                            raw = (int(wparam) >> 16) & 0xFFFF
                            delta = raw - 0x10000 if raw >= 0x8000 else raw
                            self._native_wheel_queue.put(delta)
                        except Exception:
                            pass
                        return 0
                    return _user32.CallWindowProcW(_old, h, msg, wparam, lparam)

                callback = _WNDPROC(proc)
                _user32.SetWindowLongPtrW(
                    hwnd, _GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p)
                )
                current = _user32.GetWindowLongPtrW(hwnd, _GWLP_WNDPROC)
                if current == ctypes.cast(callback, ctypes.c_void_p).value:
                    self._overlay_wheel_hooks.append((hwnd, old_proc, callback))
        except Exception as e:
            self._dbg("wheel hook exception %r" % e)

    def _uninstall_overlay_wheel_hooks(self):
        if _user32 is None:
            self._overlay_wheel_hooks.clear()
            return
        for hwnd, old_proc, proc in reversed(self._overlay_wheel_hooks):
            try:
                if _user32.IsWindow(hwnd):
                    current = _user32.GetWindowLongPtrW(hwnd, _GWLP_WNDPROC)
                    if current == ctypes.cast(proc, ctypes.c_void_p).value:
                        _user32.SetWindowLongPtrW(hwnd, _GWLP_WNDPROC, old_proc)
            except Exception:
                pass
        self._overlay_wheel_hooks.clear()

    def _apply_text_opacity(self):
        """按模式前景色重渲正文（颜色烘焙进位图）并 blit。
        字体透明度不在此处理——由 _blit_overlay 的 SourceConstantAlpha 实时叠加，
        与主窗 -alpha（窗口透明度）互不干扰。"""
        self._render_overlay()
        self._blit_overlay()

    def _cleanup_overlay(self):
        self._uninstall_overlay_wheel_hooks()
        if _gdi32 is not None:
            try:
                if self._ov_hdc:
                    _gdi32.DeleteDC(self._ov_hdc)
                if self._ov_hbm:
                    _gdi32.DeleteObject(self._ov_hbm)
            except Exception:
                pass
        self._ov_hdc = None
        self._ov_hbm = None
        self._ov_dib_ptr = None

