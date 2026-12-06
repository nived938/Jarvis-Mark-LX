"""gui/nutrition_card.py - the nutrition scan, on the HUD.

The food the user showed fills the left of a holographic card: a scan line
crosses it, then every item the model found is framed where it sits on the
plate, with its name and calories beside it. On the right the total counts up,
a ring splits it into protein, carbs and fat, and every nutrient the model
reported gets a bar - as many or as few as it sent, in the user's language.

Everything shown comes from the data; nothing about food is written here. A new
nutrient (caffeine, vitamin D, sodium...) appears because the model listed it,
labels are the model's words in the user's language, and a scan with no photo
(described in words) shows the same card without the picture.

Created and changed only on the Qt thread (JarvisUI.show_nutrition emits a
signal). Colours come from the C palette at paint time, so a re-theme repaints
it; fonts from gui.style.
"""
from __future__ import annotations

import math
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QWidget

from gui.style import px_font
from gui.theme import C

_ANIM_S = 2.6            # the build-up; after it only a slow glow moves
_FPS_BUILD = 60
_FPS_IDLE = 15

_DEFAULT_LABELS = {
    "title": "NUTRITION SCAN", "calories": "kcal", "protein": "Protein", "carbs": "Carbs",
    "fat": "Fat", "today": "Today", "portion": "Portion", "health": "Health",
    "estimate": "Estimate from the photo", "described": "Estimate from the description",
    "more": "more", "goal": "goal", "confidence": "Confidence",
}


def _col(hex_: str, alpha: int = 255) -> QColor:
    c = QColor(hex_)
    c.setAlpha(alpha)
    return c


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _phase(now: float, start: float, length: float) -> float:
    return _ease((now - start) / length) if length > 0 else 1.0


def _num(v, default=0.0) -> float:
    try:
        return float(str(v).replace(",", ".").split()[0])
    except Exception:
        return default


def _fmt(v: float) -> str:
    if v >= 100 or abs(v - round(v)) < 0.05:
        return str(int(round(v)))
    return f"{v:.1f}"


class NutritionCard(QWidget):
    closed = pyqtSignal()

    def __init__(self, data: dict, photo: bytes | None = None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._want = (920, 560)
        self._pix: QPixmap | None = None
        self._focus = -1                    # an item clicked on: its own numbers
        self._focus_at = 0.0
        self._item_rects: list[QRectF] = []
        self._close_rect = QRectF()
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update)
        self.set_data(data, photo)

    # ── data ─────────────────────────────────────────────────────────────────
    def set_data(self, data: dict, photo: bytes | None = None) -> None:
        d = dict(data or {})
        self._labels = dict(_DEFAULT_LABELS)
        self._labels.update({k: str(v) for k, v in (d.get("labels") or {}).items() if v})
        self._d = d
        self._items = [i for i in (d.get("items") or []) if isinstance(i, dict)][:8]
        self._nutrients = [n for n in (d.get("nutrients") or []) if isinstance(n, dict)
                           and n.get("name")]
        self._pix = None
        if photo:
            img = QImage.fromData(photo)
            if not img.isNull():
                self._pix = QPixmap.fromImage(img)
        self._focus = -1
        self.restart()

    def restart(self) -> None:
        self._t0 = time.monotonic()
        self._timer.start(int(1000 / _FPS_BUILD))
        self.update()

    def _numbers(self) -> dict:
        """The figures on the right: the whole meal, or the clicked item."""
        d = self._d
        if 0 <= self._focus < len(self._items):
            it = self._items[self._focus]
            return {"name": it.get("name") or "", "kcal": _num(it.get("kcal")),
                    "p": _num(it.get("protein_g")), "c": _num(it.get("carbs_g")),
                    "f": _num(it.get("fat_g")), "portion": it.get("portion") or
                    (f"{_fmt(_num(it.get('grams')))} g" if it.get("grams") else ""),
                    "item": True}
        m = d.get("macros") or {}
        return {"name": d.get("food") or "", "kcal": _num(d.get("calories_kcal")),
                "p": _num(m.get("protein_g", d.get("protein_g"))),
                "c": _num(m.get("carbs_g", d.get("carbs_g"))),
                "f": _num(m.get("fat_g", d.get("fat_g"))),
                "portion": d.get("portion") or "", "item": False}

    # ── input ────────────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        p = e.position()
        if self._close_rect.contains(p):
            self._do_close()
            return
        for i, r in enumerate(self._item_rects):
            if r.contains(p):
                self._focus = -1 if self._focus == i else i
                self._focus_at = time.monotonic()
                self._timer.start(int(1000 / _FPS_BUILD))
                self.update()
                return
        if self._focus != -1:
            self._focus = -1
            self._focus_at = time.monotonic()
            self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self._do_close()
        else:
            super().keyPressEvent(e)

    def _do_close(self) -> None:
        self._timer.stop()
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        self.hide()
        self.closed.emit()
        self.deleteLater()

    def hideEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        super().hideEvent(e)

    # ── painting ─────────────────────────────────────────────────────────────
    def paintEvent(self, _e):
        now = time.monotonic() - self._t0
        if now > _ANIM_S and time.monotonic() - self._focus_at > 0.8:
            if self._timer.interval() != int(1000 / _FPS_IDLE):
                self._timer.start(int(1000 / _FPS_IDLE))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        W, H = float(self.width()), float(self.height())
        appear = _phase(now, 0.0, 0.35)
        p.setOpacity(appear)
        self._frame(p, W, H, now)
        pad = 18.0
        top = 44.0
        left_w = min(W * 0.46, H - top - pad)
        photo_r = QRectF(pad, top, left_w, H - top - pad)
        right_r = QRectF(pad * 2 + left_w, top, W - left_w - pad * 3, H - top - pad)
        self._photo(p, photo_r, now)
        self._right(p, right_r, now)
        p.end()

    def _frame(self, p: QPainter, W: float, H: float, now: float) -> None:
        r = QRectF(1, 1, W - 2, H - 2)
        path = QPainterPath()
        path.addRoundedRect(r, 14, 14)
        p.fillPath(path, _col(C.PANEL, 252))
        glow = 0.55 + 0.25 * math.sin(now * 1.6)
        p.setPen(QPen(_col(C.PRI, int(90 + 80 * glow)), 1.4))
        p.drawPath(path)
        # corner brackets
        p.setPen(QPen(_col(C.PRI, 220), 2.2))
        L = 22.0
        for x, y, dx, dy in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                             (r.left(), r.bottom(), 1, -1), (r.right(), r.bottom(), -1, -1)):
            p.drawLine(QPointF(x + dx * 6, y + dy * 6), QPointF(x + dx * (6 + L), y + dy * 6))
            p.drawLine(QPointF(x + dx * 6, y + dy * 6), QPointF(x + dx * 6, y + dy * (6 + L)))
        # title
        p.setFont(px_font(12, QFont.Weight.Bold))
        p.setPen(_col(C.PRI))
        p.drawText(QRectF(22, 10, W - 80, 24), Qt.AlignmentFlag.AlignVCenter,
                   "◈  " + self._labels["title"].upper())
        conf = str(self._d.get("confidence") or "")
        if conf:
            p.setFont(px_font(10))
            p.setPen(_col(C.TEXT_DIM))
            p.drawText(QRectF(W - 330, 10, 270, 24),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       f"{self._labels['confidence']}: {conf}")
        self._close_rect = QRectF(W - 40, 10, 24, 24)
        p.setFont(px_font(14))
        p.setPen(_col(C.TEXT_MED))
        p.drawText(self._close_rect, Qt.AlignmentFlag.AlignCenter, "✕")

    # ── left: the food ───────────────────────────────────────────────────────
    def _photo(self, p: QPainter, r: QRectF, now: float) -> None:
        clip = QPainterPath()
        clip.addRoundedRect(r, 10, 10)
        p.save()
        p.setClipPath(clip)
        p.fillRect(r, _col(C.DARK))
        self._item_rects = []
        if self._pix is not None:
            # cover the box, zooming in gently as it appears
            k = 1.06 - 0.06 * _phase(now, 0.0, 0.9)
            pw, ph = self._pix.width(), self._pix.height()
            s = max(r.width() / pw, r.height() / ph) * k
            dw, dh = pw * s, ph * s
            dx, dy = r.center().x() - dw / 2, r.center().y() - dh / 2
            p.drawPixmap(QRectF(dx, dy, dw, dh), self._pix, QRectF(0, 0, pw, ph))
            # a faint blue grade so the overlay reads as part of the HUD
            p.fillRect(r, _col(C.PRI_GHO, 70))
            img_rect = QRectF(dx, dy, dw, dh)
        elif self._d.get("mode") == "today":
            img_rect = r
            self._timeline(p, r, now)
        else:
            img_rect = r
            self._placeholder(p, r, now)
        # scan line: one sweep down while the card builds
        sweep = (now - 0.15) / 0.9
        if 0.0 <= sweep <= 1.0:
            y = r.top() + r.height() * _ease(sweep)
            for i, a in ((0, 220), (6, 90), (14, 40)):
                p.setPen(QPen(_col(C.PRI, a), 2 if i == 0 else 8))
                p.drawLine(QPointF(r.left(), y - i), QPointF(r.right(), y - i))
        # grid shimmer
        p.setPen(QPen(_col(C.PRI, 22), 1))
        step = 28.0
        x = r.left()
        while x < r.right():
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            x += step
        y = r.top()
        while y < r.bottom():
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            y += step
        p.restore()
        if self._d.get("mode") != "today":
            self._items_on_photo(p, r, img_rect, now)
        p.setPen(QPen(_col(C.BORDER_B), 1.2))
        p.drawPath(clip)

    def _timeline(self, p: QPainter, r: QRectF, now: float) -> None:
        """Today's card: what was eaten, in order, each bar as long as its share."""
        items = self._items
        rects: dict[int, QRectF] = {}
        if not items:
            return
        peak = max((_num(i.get("kcal")) for i in items), default=1.0) or 1.0
        row_h = max(40.0, min(64.0, (r.height() - 40) / max(1, len(items))))
        y = r.top() + 20
        for n, it in enumerate(items):
            t = _phase(now, 0.3 + 0.12 * n, 0.5)
            if t <= 0:
                break
            row = QRectF(r.left() + 16, y, r.width() - 32, row_h - 8)
            p.setOpacity(t)
            focused = n == self._focus
            path = QPainterPath()
            path.addRoundedRect(row, 8, 8)
            p.fillPath(path, _col(C.AMB if focused else C.PRI_GHO, 60 if focused else 160))
            emoji = str(it.get("emoji") or "")
            x = row.left() + 10
            if emoji:
                f = QFont("Segoe UI Emoji")
                f.setPixelSize(int(row.height() * 0.55))
                p.setFont(f)
                p.drawText(QRectF(x, row.top(), row.height(), row.height()),
                           Qt.AlignmentFlag.AlignCenter, emoji)
                x += row.height() + 4
            p.setFont(px_font(12, QFont.Weight.Bold))
            p.setPen(_col(C.WHITE))
            name = p.fontMetrics().elidedText(str(it.get("name") or ""), Qt.TextElideMode.ElideRight,
                                              int(row.right() - x - 90))
            p.drawText(QRectF(x, row.top() + 4, row.right() - x - 90, row.height() / 2),
                       Qt.AlignmentFlag.AlignVCenter, name)
            p.setFont(px_font(10))
            p.setPen(_col(C.TEXT_DIM))
            p.drawText(QRectF(x, row.top() + 4, row.right() - x - 90, row.height() / 2),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       str(it.get("time") or ""))
            kcal = _num(it.get("kcal"))
            bar = QRectF(x, row.bottom() - 12, (row.right() - x - 90), 5)
            p.fillRect(bar, _col(C.BAR_BG))
            p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * kcal / peak * t, 5),
                       _col(C.AMB if focused else C.PRI))
            p.setFont(px_font(14, QFont.Weight.Bold))
            p.setPen(_col(C.AMB if focused else C.PRI))
            p.drawText(QRectF(row.right() - 86, row.top(), 80, row.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       f"{_fmt(kcal * t)} kcal")
            p.setOpacity(1.0)
            rects[n] = row
            y += row_h
            if y + row_h > r.bottom():
                break
        self._item_rects = [rects.get(i, QRectF()) for i in range(len(items))]

    def _placeholder(self, p: QPainter, r: QRectF, now: float) -> None:
        """No photo (described in words): the food's emoji (the model picks one)
        in a turning ring - or its initial when there is none."""
        name = str(self._d.get("food") or "?")
        emoji = str(self._d.get("emoji") or "").strip()
        c = r.center()
        rad = min(r.width(), r.height()) * 0.28
        p.setPen(QPen(_col(C.PRI, 120), 2))
        ang = now * 40
        for i in range(3):
            p.drawArc(QRectF(c.x() - rad - i * 14, c.y() - rad - i * 14,
                             2 * (rad + i * 14), 2 * (rad + i * 14)),
                      int((ang * (1 + i * 0.4)) * 16) % (360 * 16), 220 * 16)
        if emoji:
            f = QFont("Segoe UI Emoji")
            f.setPixelSize(max(12, int(rad * 0.95)))
            p.setFont(f)
        else:
            p.setFont(px_font(rad * 0.9, QFont.Weight.Bold))
        p.setPen(_col(C.WHITE, 230))
        p.drawText(QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad),
                   Qt.AlignmentFlag.AlignCenter, emoji or name[:1].upper())
        p.setFont(px_font(11))
        p.setPen(_col(C.TEXT_DIM))
        p.drawText(QRectF(r.left(), r.top() + 12, r.width(), 22),
                   Qt.AlignmentFlag.AlignCenter, self._labels["described"])

    def _items_on_photo(self, p: QPainter, clip_r: QRectF, img: QRectF, now: float) -> None:
        """Every item framed where it sits, with a tag: name and calories."""
        rects: dict[int, QRectF] = {}
        boxed, loose = [], []
        for i, it in enumerate(self._items):
            box = it.get("box")
            if self._pix is not None and isinstance(box, (list, tuple)) and len(box) == 4:
                boxed.append((i, it))
            else:
                loose.append((i, it))       # no place on the photo: a tag in a column
        for n, (i, it) in enumerate(boxed):
            t = _phase(now, 0.7 + 0.18 * n, 0.45)
            if t <= 0:
                continue
            y0, x0, y1, x1 = [max(0.0, min(1000.0, _num(v))) / 1000.0 for v in it["box"]]
            br = QRectF(img.left() + x0 * img.width(), img.top() + y0 * img.height(),
                        (x1 - x0) * img.width(), (y1 - y0) * img.height()).intersected(clip_r)
            if br.width() < 8 or br.height() < 8:
                loose.append((i, it))
                continue
            focused = i == self._focus
            col = C.AMB if focused else C.PRI
            L = min(br.width(), br.height()) * 0.28 * t
            p.setPen(QPen(_col(col, 235), 2.4 if focused else 1.8))
            for x, y, dx, dy in ((br.left(), br.top(), 1, 1), (br.right(), br.top(), -1, 1),
                                 (br.left(), br.bottom(), 1, -1), (br.right(), br.bottom(), -1, -1)):
                p.drawLine(QPointF(x, y), QPointF(x + dx * L, y))
                p.drawLine(QPointF(x, y), QPointF(x, y + dy * L))
            if focused:
                p.fillRect(br, _col(C.AMB, 28))
            rects[i] = br.united(self._tag(p, it, br, clip_r, t, col))
        y = clip_r.bottom() - 10
        for n, (i, it) in enumerate(reversed(loose)):
            t = _phase(now, 0.8 + 0.12 * n, 0.4)
            if t <= 0:
                continue
            text = f"{it.get('name', '')}  ·  {_fmt(_num(it.get('kcal')) * t)} kcal"
            p.setFont(px_font(12, QFont.Weight.Bold))
            w = min(clip_r.width() - 20, p.fontMetrics().horizontalAdvance(text) + 22)
            r = QRectF(clip_r.left() + 10, y - 28, w, 26)
            y -= 32
            if r.top() < clip_r.top():
                break
            col = C.AMB if i == self._focus else C.PRI
            p.setOpacity(t)
            path = QPainterPath()
            path.addRoundedRect(r, 6, 6)
            p.fillPath(path, _col(C.DARK, 210))
            p.setPen(QPen(_col(col, 200), 1.2))
            p.drawPath(path)
            p.setPen(_col(C.WHITE))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(w - 12)))
            p.setOpacity(1.0)
            rects[i] = r
        self._item_rects = [rects.get(i, QRectF()) for i in range(len(self._items))]

    def _tag(self, p: QPainter, it: dict, br: QRectF, clip_r: QRectF, t: float,
             col: str) -> QRectF:
        name = str(it.get("name") or "")
        kcal = f"{_fmt(_num(it.get('kcal')) * t)} kcal"
        p.setFont(px_font(12, QFont.Weight.Bold))
        fm = p.fontMetrics()
        w = max(fm.horizontalAdvance(name), fm.horizontalAdvance(kcal)) + 20
        h = 40.0
        x = br.left()
        y = br.top() - h - 6
        if y < clip_r.top() + 4:
            y = br.top() + 6
            x = br.left() + 6
        x = max(clip_r.left() + 4, min(x, clip_r.right() - w - 4))
        r = QRectF(x, y, w, h)
        p.setOpacity(t)
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        p.fillPath(path, _col(C.DARK, 215))
        p.setPen(QPen(_col(col, 210), 1.2))
        p.drawPath(path)
        p.setPen(_col(C.WHITE))
        p.drawText(QRectF(r.left() + 10, r.top() + 3, r.width() - 14, 18),
                   Qt.AlignmentFlag.AlignVCenter, name)
        p.setFont(px_font(11))
        p.setPen(_col(col))
        p.drawText(QRectF(r.left() + 10, r.top() + 20, r.width() - 14, 16),
                   Qt.AlignmentFlag.AlignVCenter, kcal)
        p.setOpacity(1.0)
        return r

    # ── right: the numbers ───────────────────────────────────────────────────
    def _right(self, p: QPainter, r: QRectF, now: float) -> None:
        nums = self._numbers()
        tf = time.monotonic() - self._focus_at if self._focus_at else 99.0
        k = _phase(now, 0.3, 1.2) * (_phase(tf, 0.0, 0.6) if tf < 1.0 else 1.0)
        x, y, w = r.left(), r.top(), r.width()
        # name + portion
        p.setOpacity(_phase(now, 0.15, 0.4))
        p.setFont(px_font(20, QFont.Weight.Bold))
        p.setPen(_col(C.WHITE))
        name = p.fontMetrics().elidedText(str(nums["name"]), Qt.TextElideMode.ElideRight, int(w))
        p.drawText(QRectF(x, y, w, 30), Qt.AlignmentFlag.AlignVCenter, name)
        sub = str(nums["portion"] or "")
        if self._pix is not None and not nums["item"] and self._d.get("mode") != "today":
            sub = (sub + "  ·  " if sub else "") + self._labels["estimate"]
        p.setFont(px_font(11))
        p.setPen(_col(C.TEXT_DIM))
        p.drawText(QRectF(x, y + 30, w, 18), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight, int(w)))
        p.setOpacity(1.0)
        y += 56
        # calories + ring
        ring = 132.0
        ring_r = QRectF(x + w - ring - 4, y, ring, ring)
        p.setFont(px_font(54, QFont.Weight.Bold))
        p.setPen(_col(C.PRI))
        p.drawText(QRectF(x, y, w - ring - 16, 70), Qt.AlignmentFlag.AlignVCenter,
                   _fmt(nums["kcal"] * k))
        p.setFont(px_font(14, QFont.Weight.Bold))
        p.setPen(_col(C.TEXT_MED))
        p.drawText(QRectF(x + 2, y + 66, w - ring - 16, 20), Qt.AlignmentFlag.AlignVCenter,
                   self._labels["calories"])
        self._ring(p, ring_r, nums, _phase(now, 0.5, 1.1), k)
        # macro legend
        y += 96
        macros = (("p", "protein", C.PRI), ("c", "carbs", C.AMB), ("f", "fat", C.ACC))
        col_w = (w - ring - 16) / 3.0
        for n, (key, label, colr) in enumerate(macros):
            cx = x + n * col_w
            p.setOpacity(_phase(now, 0.7 + n * 0.1, 0.4))
            p.fillRect(QRectF(cx, y + 6, 4, 30), _col(colr))
            p.setFont(px_font(18, QFont.Weight.Bold))
            p.setPen(_col(C.WHITE))
            p.drawText(QRectF(cx + 10, y, col_w - 10, 24), Qt.AlignmentFlag.AlignVCenter,
                       f"{_fmt(nums[key] * k)} g")
            p.setFont(px_font(11))
            p.setPen(_col(C.TEXT_DIM))
            p.drawText(QRectF(cx + 10, y + 22, col_w - 10, 16), Qt.AlignmentFlag.AlignVCenter,
                       self._labels[label])
        p.setOpacity(1.0)
        y = max(y + 54, ring_r.bottom() + 14)
        # nutrients
        bottom = r.bottom() - (64 if self._d.get("today") else 26)
        y = self._nutrient_rows(p, QRectF(x, y, w, max(0.0, bottom - y)), now)
        # highlights
        self._chips(p, QRectF(x, bottom - 2, w, 26), now)
        # today
        if self._d.get("today"):
            self._today(p, QRectF(x, r.bottom() - 34, w, 34), now)

    def _ring(self, p: QPainter, r: QRectF, nums: dict, t: float, k: float) -> None:
        kc = (nums["p"] * 4, nums["c"] * 4, nums["f"] * 9)
        total = sum(kc) or 1.0
        p.setPen(QPen(_col(C.BAR_BG), 12, cap=Qt.PenCapStyle.FlatCap))
        inner = r.adjusted(8, 8, -8, -8)
        p.drawArc(inner, 0, 360 * 16)
        start = 90.0
        for share, colr in zip(kc, (C.PRI, C.AMB, C.ACC)):
            span = 360.0 * share / total * t
            if span > 0.5:
                p.setPen(QPen(_col(colr), 12, cap=Qt.PenCapStyle.FlatCap))
                p.drawArc(inner, int(start * 16), int(-span * 16))
            start -= 360.0 * share / total * t
        score = self._d.get("health_score")
        p.setFont(px_font(22, QFont.Weight.Bold))
        p.setPen(_col(C.WHITE))
        if score is not None:
            p.drawText(inner.adjusted(0, -8, 0, -8), Qt.AlignmentFlag.AlignCenter,
                       _fmt(_num(score) * k))
            p.setFont(px_font(10))
            p.setPen(_col(C.TEXT_DIM))
            p.drawText(inner.adjusted(0, 26, 0, 26), Qt.AlignmentFlag.AlignCenter,
                       f"{self._labels['health']} /10")
        else:
            pct = int(round(100 * kc[0] / total * k)) if total > 1 else 0
            p.drawText(inner.adjusted(0, -8, 0, -8), Qt.AlignmentFlag.AlignCenter, f"{pct}%")
            p.setFont(px_font(10))
            p.setPen(_col(C.TEXT_DIM))
            p.drawText(inner.adjusted(0, 26, 0, 26), Qt.AlignmentFlag.AlignCenter,
                       self._labels["protein"])

    def _nutrient_rows(self, p: QPainter, r: QRectF, now: float) -> float:
        rows = self._nutrients
        if 0 <= self._focus < len(self._items):
            rows = [n for n in (self._items[self._focus].get("nutrients") or [])
                    if isinstance(n, dict) and n.get("name")] or rows
        if not rows or r.height() < 22:
            return r.top()
        row_h = max(22.0, min(30.0, r.height() / max(1, len(rows))))
        fits = max(1, int(r.height() // row_h))
        shown = rows if len(rows) <= fits else rows[:fits - 1]
        peak = max((_num(n.get("amount")) for n in shown), default=1.0) or 1.0
        y = r.top()
        name_w = r.width() * 0.36
        val_w = r.width() * 0.2
        for i, n in enumerate(shown):
            t = _phase(now, 0.9 + 0.07 * i, 0.5)
            if t <= 0:
                break
            p.setOpacity(t)
            p.setFont(px_font(12))
            p.setPen(_col(C.TEXT))
            p.drawText(QRectF(r.left(), y, name_w, row_h), Qt.AlignmentFlag.AlignVCenter,
                       p.fontMetrics().elidedText(str(n.get("name")), Qt.TextElideMode.ElideRight,
                                                  int(name_w - 6)))
            amount = _num(n.get("amount"))
            p.setFont(px_font(12, QFont.Weight.Bold))
            p.setPen(_col(C.WHITE))
            p.drawText(QRectF(r.left() + name_w, y, val_w, row_h), Qt.AlignmentFlag.AlignVCenter,
                       f"{_fmt(amount * t)} {n.get('unit') or ''}".strip())
            bar = QRectF(r.left() + name_w + val_w, y + row_h / 2 - 3, r.width() - name_w - val_w - 40, 6)
            p.fillRect(bar, _col(C.BAR_BG))
            pct = n.get("daily_pct")
            frac = (_num(pct) / 100.0) if pct is not None else amount / peak
            frac = max(0.0, min(1.0, frac)) * t
            level = str(n.get("level") or "").lower()
            colr = C.RED if level == "high" and n.get("bad") else (
                C.GREEN if level == "high" and n.get("good") else C.PRI)
            p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * frac, bar.height()), _col(colr))
            if pct is not None:
                p.setFont(px_font(10))
                p.setPen(_col(C.TEXT_DIM))
                p.drawText(QRectF(bar.right() + 4, y, 36, row_h),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                           f"{int(round(_num(pct)))}%")
            y += row_h
        p.setOpacity(1.0)
        if len(shown) < len(rows):
            p.setFont(px_font(10))
            p.setPen(_col(C.TEXT_DIM))
            p.drawText(QRectF(r.left(), y, r.width(), row_h), Qt.AlignmentFlag.AlignVCenter,
                       f"+{len(rows) - len(shown)} {self._labels['more']}")
            y += row_h
        return y

    def _chips(self, p: QPainter, r: QRectF, now: float) -> None:
        chips = [str(c) for c in (self._d.get("highlights") or []) if c][:4]
        x = r.left()
        p.setFont(px_font(11, QFont.Weight.Bold))
        for i, c in enumerate(chips):
            t = _phase(now, 1.5 + 0.12 * i, 0.4)
            if t <= 0:
                break
            w = p.fontMetrics().horizontalAdvance(c) + 20
            if x + w > r.right():
                break
            cr = QRectF(x, r.top(), w, 22)
            p.setOpacity(t)
            path = QPainterPath()
            path.addRoundedRect(cr, 11, 11)
            p.fillPath(path, _col(C.PRI_GHO, 230))
            p.setPen(QPen(_col(C.PRI_DIM), 1))
            p.drawPath(path)
            p.setPen(_col(C.TEXT))
            p.drawText(cr, Qt.AlignmentFlag.AlignCenter, c)
            x += w + 8
        p.setOpacity(1.0)

    def _today(self, p: QPainter, r: QRectF, now: float) -> None:
        td = self._d.get("today") or {}
        kcal = _num(td.get("kcal"))
        goal = _num(td.get("goal_kcal"))
        t = _phase(now, 1.6, 0.9)
        p.setOpacity(_phase(now, 1.5, 0.4))
        p.setFont(px_font(12, QFont.Weight.Bold))
        p.setPen(_col(C.TEXT_MED))
        text = f"{self._labels['today']}: {_fmt(kcal * t)} kcal"
        if goal:
            text += f"  /  {_fmt(goal)} {self._labels['goal']}"
        p.drawText(QRectF(r.left(), r.top(), r.width(), 16), Qt.AlignmentFlag.AlignVCenter, text)
        bar = QRectF(r.left(), r.top() + 20, r.width(), 7)
        p.fillRect(bar, _col(C.BAR_BG))
        frac = min(1.0, kcal / goal) if goal else 0.0
        over = goal and kcal > goal
        p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * frac * t, bar.height()),
                   _col(C.RED if over else C.GREEN))
        p.setOpacity(1.0)
