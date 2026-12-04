"""
知識グラフ図 (plot_kg_example.py / plot_kg_schema.py) の共通描画部品。

座標はインチ単位。描画中は大きな仮のキャンバスに描き、最後に finalize() で
内容の範囲に合わせて切り詰める。ボックスの幅は文字の実測幅から決めるため、
文字サイズを変えてもレイアウトが崩れない。
"""

import io

import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
from PIL import Image

plt.rcParams['font.family'] = 'Hiragino Sans'
plt.rcParams['svg.fonttype'] = 'none'
plt.rcParams['pdf.fonttype'] = 42

# ── 配色: ノード種別ごとにカテゴリ色を固定順で割り当てる ────────────────────
# 色は種別の識別にのみ使い、文字は常に本文色で描く。
KINDS = {
    'Inscription':  ('#2a78d6', 'Inscription'),
    'Person':       ('#eb6834', 'Person reference'),
    'Community':    ('#1baf7a', 'Community reference'),
    'Career':       ('#eda100', 'Career statement'),
    'Benefaction':  ('#e87ba4', 'Benefaction / object statement'),
    'Status':       ('#008300', 'Social status statement'),
    'Relationship': ('#6250d6', 'Relationship statement'),
    'Resource':     ('#8a8a85', 'Shared resource'),
    'Vocab':        ('#8a8a85', 'Controlled vocabulary (SKOS concept)'),
}
VOCAB_LS = (0, (4, 2))
INK = '#1f1f1f'
MUTED = '#5f5f5a'
EDGE = '#55554f'

FS_TITLE = 12.5
FS_LINE = 11.5
FS_EDGE = 10.5
FS_NOTE = 11
LINE_H = 0.245
PAD = 0.12
TXT_X = 0.15
PROP_GAP = 0.09

CANVAS = (60, 40)


def tint(hex_color: str, amount: float = 0.86) -> str:
    """hex を白と混ぜた淡色 (塗り用)。"""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    mix = lambda c: round(c + (255 - c) * amount)
    return f'#{mix(r):02x}{mix(g):02x}{mix(b):02x}'


def setup():
    fig = plt.figure(figsize=CANVAS)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, CANVAS[0])
    ax.set_ylim(0, CANVAS[1])
    ax.axis('off')
    return fig, ax


def finalize(fig, ax, x0, x1, y0, y1):
    """描画範囲を [x0, x1] × [y0, y1] に切り詰める (1 データ単位 = 1 インチを保つ)。"""
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    fig.set_size_inches(x1 - x0, y1 - y0)


def save(fig, out_dir, stem, tiff=False):
    exts = ['png', 'pdf', 'svg']
    for ext in exts:
        fig.savefig(out_dir / f'{stem}.{ext}', dpi=200 if ext == 'png' else None,
                    facecolor='white')
    # 投稿用のラスタ版。線画・文字を含む図なので 600 dpi、LZW 圧縮で保存する。
    # 投稿システムによってはアルファチャンネルを受け付けないため RGB にする
    if tiff:
        buf = io.BytesIO()
        fig.savefig(buf, format='png', dpi=600, facecolor='white')
        Image.MAX_IMAGE_PIXELS = None          # 600 dpi だと既定の上限を超える
        Image.open(buf).convert('RGB').save(out_dir / f'{stem}.tiff',
                                            compression='tiff_lzw', dpi=(600, 600))
        exts.append('tiff')
    print(f'→ {out_dir / stem}.{{{",".join(exts)}}}')


def measure(ax, s: str, size: float, weight='normal', style='normal') -> float:
    """文字列の描画幅 (インチ)。"""
    t = ax.text(0, 0, s, fontsize=size, fontweight=weight, style=style)
    w = t.get_window_extent(renderer=ax.figure.canvas.get_renderer()).width / ax.figure.dpi
    t.remove()
    return w


class Box:
    def __init__(self, x, top, w, h):
        self.x, self.top, self.w, self.h = x, top, w, h

    @property
    def right(self): return self.x + self.w
    @property
    def bottom(self): return self.top - self.h
    @property
    def cx(self): return self.x + self.w / 2
    @property
    def cy(self): return self.top - self.h / 2
    def t(self, dx=0): return (self.cx + dx, self.top)
    def b(self, dx=0): return (self.cx + dx, self.bottom)
    def l(self, dy=0): return (self.x, self.cy + dy)
    def r(self, dy=0): return (self.right, self.cy + dy)


PAIR_GAP = 0.4   # 1 行に並べた (prop, value) 組の間隔


def _rows(lines):
    """
    lines の各項目を (prop, [value 行...]) に正規化する。
    項目が list のときは複数の (prop, value) を 1 行に並べる ('pairs' として返す)。
    """
    out = []
    for item in lines:
        if isinstance(item, list):
            out.append(('pairs', item))
            continue
        prop, value = item if isinstance(item, tuple) else ('', item)
        out.append((prop, value.split('\n')))
    return out


def _pairs_width(ax, pairs):
    w = 0
    for prop, value in pairs:
        w += (measure(ax, prop, FS_LINE) + PROP_GAP if prop else 0) + measure(ax, value, FS_LINE)
    return w + PAIR_GAP * (len(pairs) - 1)


def node_size(ax, title, lines=()):
    rows = _rows(lines)
    w = measure(ax, title, FS_TITLE, 'bold')
    n = 1
    for prop, vals in rows:
        if prop == 'pairs':
            w = max(w, _pairs_width(ax, vals))
            n += 1
            continue
        pw = measure(ax, prop, FS_LINE) + PROP_GAP if prop else 0
        w = max(w, pw + max(measure(ax, v, FS_LINE) for v in vals))
        n += len(vals)
    return w + 2 * TXT_X, 2 * PAD + n * LINE_H


def node(ax, x, top, kind, title, lines=(), w=None, h=None):
    """
    title: 1 行目 (太字)。lines: (prop, value) または str。value は '\\n' で折り返せる
    (2 行目以降は値の位置に揃える)。w, h を省略すると文字の実測から決める。
    """
    aw, ah = node_size(ax, title, lines)
    w, h = w or aw, h or ah
    color = KINDS[kind][0]
    ax.add_patch(FancyBboxPatch(
        (x, top - h), w, h, boxstyle='round,pad=0,rounding_size=0.07',
        facecolor=tint(color), edgecolor=color, linewidth=1.5,
        linestyle=VOCAB_LS if kind == 'Vocab' else '-', zorder=3))
    y = top - PAD - LINE_H / 2
    ax.text(x + TXT_X, y, title, fontsize=FS_TITLE, fontweight='bold',
            color=INK, va='center', ha='left', zorder=4)
    for prop, vals in _rows(lines):
        vx = x + TXT_X
        if prop == 'pairs':
            y -= LINE_H
            for pp, value in vals:
                if pp:
                    ax.text(vx, y, pp, fontsize=FS_LINE, color=MUTED, va='center',
                            ha='left', zorder=4)
                    vx += measure(ax, pp, FS_LINE) + PROP_GAP
                ax.text(vx, y, value, fontsize=FS_LINE, color=INK, va='center',
                        ha='left', zorder=4)
                vx += measure(ax, value, FS_LINE) + PAIR_GAP
            continue
        if prop:
            ax.text(vx, y - LINE_H, prop, fontsize=FS_LINE, color=MUTED,
                    va='center', ha='left', zorder=4)
            vx += measure(ax, prop, FS_LINE) + PROP_GAP
        for v in vals:
            y -= LINE_H
            ax.text(vx, y, v, fontsize=FS_LINE, color=INK, va='center', ha='left', zorder=4)
    return Box(x, top, w, h)


def label(ax, x, y, s, ha='center', rotation=0):
    ax.text(x, y, s, fontsize=FS_EDGE, style='italic', color=MUTED, ha=ha, va='center',
            rotation=rotation, zorder=5,
            bbox=dict(boxstyle='round,pad=0.12', facecolor='white', edgecolor='none',
                      alpha=0.95))


def edge(ax, p, q, text=None, rad=0.0, label_pos=0.5, label_off=(0, 0), ha='center',
         lw=1.2):
    ax.add_patch(FancyArrowPatch(
        p, q, arrowstyle='-|>', mutation_scale=12, linewidth=lw, color=EDGE,
        connectionstyle=f'arc3,rad={rad}', shrinkA=1, shrinkB=1, zorder=2))
    if text:
        label(ax, p[0] + (q[0] - p[0]) * label_pos + label_off[0],
              p[1] + (q[1] - p[1]) * label_pos + label_off[1], text, ha=ha)


def wrap(ax, text, width, size):
    """width (インチ) に収まるよう単語単位で折り返す。"""
    lines, cur = [], ''
    for word in text.split(' '):
        cand = f'{cur} {word}'.strip()
        if cur and measure(ax, cand, size) > width:
            lines.append(cur)
            cur = word
        else:
            cur = cand
    return lines + [cur]


def legend(ax, x, top, kinds, notes, width, columns=2):
    """種別の凡例と注記。返り値は下端の y。"""
    ax.text(x, top, 'Legend', fontsize=FS_TITLE, fontweight='bold', color=INK, va='center')
    y = top - 0.38
    col_w = width / columns
    for n, kind in enumerate(kinds):
        color, text = KINDS[kind]
        cx = x + (n % columns) * col_w
        cy = y - (n // columns) * 0.32
        ax.add_patch(FancyBboxPatch((cx, cy - 0.1), 0.4, 0.2,
                                    boxstyle='round,pad=0,rounding_size=0.04',
                                    facecolor=tint(color), edgecolor=color, lw=1.4,
                                    linestyle=VOCAB_LS if kind == 'Vocab' else '-'))
        ax.text(cx + 0.52, cy, text, fontsize=FS_LINE, color=INK, va='center')
    y -= ((len(kinds) + columns - 1) // columns) * 0.32 + 0.12
    for note in notes:
        for line in wrap(ax, note, width, FS_NOTE):
            ax.text(x, y, line, fontsize=FS_NOTE, color=MUTED, va='center')
            y -= 0.24
        y -= 0.06
    return y
