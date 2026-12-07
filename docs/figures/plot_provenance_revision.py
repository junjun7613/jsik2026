#!/usr/bin/env python3
"""
論文用の図: 解釈の修正が RDF 上で連続的に記録される仕組み (1 碑文の実例)。

EDCS-17701284 の人物 2 の経歴 career_path[0] ("adlectus de[curio]") について、
create_rdf_himiko.py が変更記録 (docs/CHANGE_LOG_SPEC.md) から出力する

  graph/provenance            解釈行為。hmkia:revises は、その行為が置き換えた値を
                              作った行為 (値を足しただけの行為は抽出) を指す
  graph/{EDCS}/claude/{日付}   CareerStatement の版。値を変えた行為ごとに _vN ができ、
                              prov:wasRevisionOf で前の版、prov:wasGeneratedBy で行為を指す

を 1 枚に示す。版・行為・値・日付は
pipeline/provenance/rdf_output_himiko/claude/all.trig (2026-12-04 生成) から取った。
hmkia:revises はこの碑文での関係だけを描く (行為のノードは全碑文で共有される)。
右端の人手校訂の行為と _v4 は仕組みの説明のための想定で、破線で描く
(反映済みの人手校訂はまだない)。

Usage:
    python docs/figures/plot_provenance_revision.py
        → docs/figures/provenance_revision.{png,pdf,svg,tiff}
"""

from pathlib import Path

from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from kg_draw import (EDGE, FS_NOTE, FS_TITLE, KINDS, MUTED, finalize, label,
                     legend, node, node_size, save, setup)

OUT_DIR = Path(__file__).parent
STEM = 'provenance_revision'
M = 0.4

# 解釈行為の色。言明の色は kg_example / kg_schema と揃える
KINDS['Act'] = ('#3d5a80', 'Interpretation act (graph/provenance)')
KINDS['Career'] = (KINDS['Career'][0], 'Career statement version (graph/.../claude)')

G = 1.55          # 列の間隔 (矢印ラベルが入る幅)
ROW_GAP = 1.25    # 行為の行と言明の行の間
FRAME_PAD = 0.3
FRAME_HEAD = 0.42
ARC_ROOM = 1.0    # 抽出へ戻る revises の弧のための余白
DASH = (0, (4, 3))


def arrow(ax, p, q, text=None, pos=0.5, off=(0, 0), ha='center', dashed=False, rad=0.0):
    ax.add_patch(FancyArrowPatch(
        p, q, arrowstyle='-|>', mutation_scale=12, linewidth=1.2, color=EDGE,
        linestyle=DASH if dashed else '-', connectionstyle=f'arc3,rad={rad}',
        shrinkA=1, shrinkB=1, zorder=2))
    if text:
        label(ax, p[0] + (q[0] - p[0]) * pos + off[0], p[1] + (q[1] - p[1]) * pos + off[1],
              text, ha=ha)


def frame(ax, x0, y0, x1, y1, name, color=MUTED, below=False):
    """破線の枠 (名前付きグラフ)。below=True なら名前を枠の下に置く (上辺を矢印が通るとき)。"""
    ax.add_patch(FancyBboxPatch(
        (x0, y0), x1 - x0, y1 - y0, boxstyle='round,pad=0,rounding_size=0.15',
        facecolor='none', edgecolor=color, linewidth=1.3, linestyle=(0, (5, 3)), zorder=0))
    ty = y0 - 0.26 if below else y1 - FRAME_HEAD / 2 - 0.04
    ax.text(x0 + 0.18, ty, name, fontsize=FS_NOTE, fontweight='bold', color=color,
            va='center', ha='left')


def dashed_box(ax):
    """直前に node() が追加した枠を破線にする (想定の要素)。"""
    patch = ax.patches[-1]
    patch.set_linestyle(DASH)
    patch.set_facecolor('white')


def main():
    fig, ax = setup()
    TOP = 39.0

    UPD = 'hmkia:InterpretationUpdateAct'
    C = {
        'a1': ('Extraction', ['hmkia:InterpretationCreationAct',
                              ('agent', 'claude-sonnet-4-5'), ('date', '2026-04-21')]),
        'a2': ('Location enrichment', [UPD, ('agent', 'claude-sonnet-4-5'),
                                       ('date', '2026-04-22')]),
        'a3': ('Position classification v1.0', [UPD, ('agent', 'rule-based'),
                                                ('date', '2026-10-17')]),
        'a4': ('Position classification v1.1', [UPD, ('agent', 'rule-based'),
                                                ('date', '2026-11-22')]),
        'a5': ('Manual correction', [UPD, ('agent', 'human editor'),
                                     ('date', '(later)')]),
        'v0': ('career/2_v0', [('positionText', '"adlectus de[curio]"'),
                               ('positionType', 'local_administration')]),
        'v1': ('career/2_v1', [('+ location', '"c(olonorum) c(oloniae)\n'
                                              'C(oncordiae) I(uliae)\n'
                                              '[K(arthaginis)]"')]),
        'v2': ('career/2_v2', [('+ positionCanonical', 'adlectus'),
                               ('+ positionTier', 'tier_senatorial')]),
        'v3': ('career/2_v3', [('Δ positionTier', 'tier_municipal')]),
        'v4': ('career/2_v4', [('Δ …', '(corrected value)')]),
    }
    S = {k: node_size(ax, *v) for k, v in C.items()}
    W = lambda k: S[k][0]
    H = lambda k: S[k][1]

    ELL = '… 7 further acts'
    ell_w = 1.9
    FX = M + 0.1
    x = FX + FRAME_PAD
    cols = []
    for w in (max(W('a1'), W('v0')), max(W('a2'), W('v1')), ell_w,
              max(W('a3'), W('v2')), max(W('a4'), W('v3')), max(W('a5'), W('v4'))):
        cols.append((x, w))
        x += w + G
    center = lambda col, w: cols[col][0] + (cols[col][1] - w) / 2

    # ── 1 行目: 解釈行為 ───────────────────────────────────────────────────
    act_top = TOP - FRAME_HEAD - ARC_ROOM
    act_h = max(H(k) for k in ('a1', 'a2', 'a3', 'a4', 'a5'))
    a1 = node(ax, center(0, W('a1')), act_top, 'Act', *C['a1'], h=act_h)
    a2 = node(ax, center(1, W('a2')), act_top, 'Act', *C['a2'], h=act_h)
    a3 = node(ax, center(3, W('a3')), act_top, 'Act', *C['a3'], h=act_h)
    a4 = node(ax, center(4, W('a4')), act_top, 'Act', *C['a4'], h=act_h)
    a5 = node(ax, center(5, W('a5')), act_top, 'Act', *C['a5'], h=act_h)
    dashed_box(ax)

    ay = a1.cy
    ell_cx = cols[2][0] + cols[2][1] / 2
    ax.text(ell_cx, ay, ELL, fontsize=FS_TITLE, color=MUTED, ha='center', va='center')

    # revises: この碑文で置き換えた値の作り手 (足しただけの行為は抽出)
    arrow(ax, (a2.x, ay), (a1.right, ay), 'hmkia:revises', off=(0, 0.2))
    arrow(ax, (a4.x, ay), (a3.right, ay), 'hmkia:revises', off=(0, 0.2))
    arrow(ax, (a5.x, ay), (a4.right, ay), 'hmkia:revises', off=(0, 0.2), dashed=True)
    p, q = (a3.cx, a3.top), (a1.cx + 0.6, a1.top)
    rad = 0.13
    arrow(ax, p, q, rad=rad)
    label(ax, (p[0] + q[0]) / 2, a1.top + abs(p[0] - q[0]) * rad / 2, 'hmkia:revises')

    prov_bottom = a1.bottom - FRAME_PAD
    right = a5.right + FRAME_PAD
    frame(ax, FX, prov_bottom, right, TOP, 'graph/provenance', KINDS['Act'][0])

    ax.add_patch(FancyArrowPatch((a2.x, TOP + 0.28), (a5.right, TOP + 0.28),
                                 arrowstyle='-|>', mutation_scale=14, linewidth=1.0,
                                 color=MUTED))
    ax.text(a2.x - 0.15, TOP + 0.28, 'time', fontsize=FS_NOTE, style='italic',
            color=MUTED, ha='right', va='center')

    # ── 2 行目: 経歴の言明の版 ───────────────────────────────────────────────
    row2_frame_top = prov_bottom - ROW_GAP
    row2_top = row2_frame_top - FRAME_PAD
    v_h = max(H(k) for k in ('v0', 'v1', 'v2', 'v3', 'v4'))
    vs = []
    for k, col in (('v0', 0), ('v1', 1), ('v2', 3), ('v3', 4), ('v4', 5)):
        vs.append(node(ax, center(col, W(k)), row2_top, 'Career', *C[k], h=v_h))
    dashed_box(ax)
    v0, v1, v2, v3, v4 = vs

    row2_bottom = v0.bottom - FRAME_PAD
    frame(ax, FX, row2_bottom, right, row2_frame_top,
          'graph/EDCS-17701284/claude/2026-04-21', KINDS['Career'][0], below=True)

    mid = (prov_bottom + row2_frame_top) / 2
    gen_pos = (row2_top - mid) / (row2_top - (act_top - act_h))
    for v, a, dashed in ((v0, a1, False), (v1, a2, False), (v2, a3, False),
                         (v3, a4, False), (v4, a5, True)):
        arrow(ax, (a.cx, v.top), (a.cx, a.bottom), 'prov:wasGeneratedBy',
              pos=gen_pos, off=(0.1, 0), ha='left', dashed=dashed)
    vy = v0.top - 0.42
    arrow(ax, (v1.x, vy), (v0.right, vy), 'prov:wasRevisionOf', off=(0, 0.2))
    arrow(ax, (v2.x, vy), (v1.right, vy), 'prov:wasRevisionOf', off=(0, 0.2))
    arrow(ax, (v3.x, vy), (v2.right, vy), 'prov:wasRevisionOf', off=(0, 0.2))
    arrow(ax, (v4.x, vy), (v3.right, vy), 'prov:wasRevisionOf', off=(0, 0.2), dashed=True)

    # ── 凡例 ───────────────────────────────────────────────────────────────
    bottom = legend(ax, FX, row2_bottom - 0.95, ['Act', 'Career'], [
        'Each act that changes a value of the statement mints a new version with its own '
        'URI; earlier versions stay in the graph. Every version carries the full '
        'statement; a box lists only what its act added (+) or changed (Δ).',
        'hmkia:revises points to the act whose value was replaced; an act that only adds '
        'values points to the extraction. Arrows are shown for this inscription.',
        'Dashed: a manual correction would continue the same chains (illustrative).',
        'Example: EDCS-17701284, person 2, career entry 0. URIs abbreviated.'],
        width=right - FX - 0.3, columns=2)

    finalize(fig, ax, 0, right + M, bottom + 0.05, TOP + 0.6)
    save(fig, OUT_DIR, STEM, tiff=True)


if __name__ == '__main__':
    main()
