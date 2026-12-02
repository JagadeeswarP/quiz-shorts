#!/usr/bin/env python3
"""Story Short renderer ("Failure Mode" quiz + story hybrid): 1080x1920, 30 fps, Kokoro narration, captions.
usage: python3 story.py stories/<name>.json out.mp4          (render)
       python3 story.py stories/<name>.json /tmp/x 2.0,9.5   (still frames; timings use real narration)

A story is a list of scenes. Each scene has `say` (narration), optional `hold` (extra seconds after speech),
optional `timer` (3-second countdown after speech), `stick` [[at, mood], ...] and `items`: drawing primitives
that appear at `at` seconds into the scene and animate over `dur`:
  text {t, x, y, size, color}         emoji {e, x, y, h}
          mars {x, y, r}               probe {path [[x,y],...]}
  line {pts, color, w, dash}          box {x, y, w, h, t, sub, color}   bar {x, y, len, h, color, t}
  bridge {y, x0, x1, tower_h, mode still|wave|twist, amp, hz, truss, fall_at}  (suspension bridge side view)
  quiz {q, options, answer, reveal}   (reveal = seconds into scene when the right answer lights up)
Coordinates are on the 1080x1920 canvas. Keep the visual area y 200-1150; captions sit at y 1290; the stick
man stands bottom-left; keep x > 950 between y 1000-1700 clear for the Shorts buttons.
"""
import json, sys, math, subprocess, wave, os
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from quiz import F, INK, ease, back, rr, stick, emoji_img, W, H, FPS, SR, tone, add

PAL = {'bg': (9, 22, 46), 'grid': (22, 48, 88), 'ink': (225, 238, 255), 'cyan': (90, 200, 255),
       'orange': (255, 140, 50), 'red': (255, 80, 80), 'green': (80, 220, 130), 'dim': (120, 150, 190), 'yellow': (255, 214, 90)}
def C(c): return PAL.get(c, c) if isinstance(c, str) else tuple(c)

def build_bg(st):
    pal = {**PAL, **{k: tuple(v) for k, v in st.get('palette', {}).items()}}; PAL.update(pal)
    im = Image.new('RGBA', (W, H), PAL['bg'] + (255,)); d = ImageDraw.Draw(im)
    for x in range(0, W, 60): d.line([(x, 0), (x, H)], fill=PAL['grid'], width=1 if x % 240 else 2)
    for y in range(0, H, 60): d.line([(0, y), (W, y)], fill=PAL['grid'], width=1 if y % 240 else 2)
    # vignette
    v = Image.new('L', (W, H), 0); vd = ImageDraw.Draw(v)
    for k in range(12): vd.rectangle((k * 25, k * 40, W - k * 25, H - k * 40), outline=int(255 * (1 - k / 12) ** 2 * 0.6), width=40)
    dark = Image.new('RGBA', (W, H), (0, 0, 0, 0)); dark.putalpha(v.filter(ImageFilter.GaussianBlur(60)))
    im.alpha_composite(dark)
    return im

def poly_at(pts, u):
    """point and partial polyline at fraction u of total length"""
    seg = [math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]; L = sum(seg) or 1; tgt = u * L; out = [tuple(pts[0])]
    for i, s in enumerate(seg):
        if tgt <= s:
            f = tgt / s if s else 0; p = (pts[i][0] + (pts[i + 1][0] - pts[i][0]) * f, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * f)
            out.append(p); return p, out
        tgt -= s; out.append(tuple(pts[i + 1]))
    return tuple(pts[-1]), out

def smooth(pts, n=24):
    """Catmull-Rom through control points"""
    if len(pts) < 3: return pts
    P = [pts[0]] + pts + [pts[-1]]; out = []
    for i in range(1, len(P) - 2):
        p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
        for k in range(n):
            t = k / n; t2, t3 = t * t, t * t * t
            out.append(tuple(0.5 * (2 * p1[j] + (-p0[j] + p2[j]) * t + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * t2 + (-p0[j] + 3 * p1[j] - 3 * p2[j] + p3[j]) * t3) for j in (0, 1)))
    out.append(tuple(pts[-1])); return out

def dashed(d, pts, color, w, dash):
    acc = 0; on = True
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]; s = math.dist(a, b)
        if s == 0: continue
        pos = 0
        while pos < s:
            step = min(dash - acc, s - pos); p0 = (a[0] + (b[0] - a[0]) * pos / s, a[1] + (b[1] - a[1]) * pos / s)
            p1 = (a[0] + (b[0] - a[0]) * (pos + step) / s, a[1] + (b[1] - a[1]) * (pos + step) / s)
            if on: d.line([p0, p1], fill=color, width=w)
            pos += step; acc += step
            if acc >= dash: acc = 0; on = not on

def draw_probe(im, x, y, s=1.0, ang=0):
    t = Image.new('RGBA', (160, 160), (0, 0, 0, 0)); d = ImageDraw.Draw(t)
    d.rectangle((62, 60, 98, 100), fill=(230, 200, 120), outline=INK, width=3)          # body (foil)
    for sx in (-1, 1):
        x0 = 80 + sx * 22; x1 = 80 + sx * 72
        d.rectangle((min(x0, x1), 70, max(x0, x1), 90), fill=(60, 110, 200), outline=(200, 230, 255), width=2)  # panels
    d.ellipse((70, 40, 90, 60), fill=(240, 240, 240), outline=INK, width=2)              # dish
    t = t.rotate(ang, resample=Image.BICUBIC).resize((int(160 * s), int(160 * s)), Image.LANCZOS)
    im.alpha_composite(t, (int(x - t.width / 2), int(y - t.height / 2)))

def draw_mars(im, x, y, r, glow=0.0):
    m = Image.new('RGBA', (int(r * 2.6), int(r * 2.6)), (0, 0, 0, 0)); d = ImageDraw.Draw(m); c = r * 1.3
    d.ellipse((c - r * 1.12, c - r * 1.12, c + r * 1.12, c + r * 1.12), fill=(255, 150, 90, int(40 + 120 * glow)))
    m = m.filter(ImageFilter.GaussianBlur(r * 0.08)); d = ImageDraw.Draw(m)
    d.ellipse((c - r, c - r, c + r, c + r), fill=(200, 85, 45))
    rng = np.random.default_rng(7)
    for _ in range(14):
        a, rr_ = rng.uniform(0, 2 * math.pi), rng.uniform(0, r * 0.8); cr = rng.uniform(r * 0.04, r * 0.13)
        cx, cy = c + math.cos(a) * rr_, c + math.sin(a) * rr_
        d.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=(170, 65, 35))
    d.ellipse((c - r * 0.45, c - r * 0.98, c + r * 0.35, c - r * 0.8), fill=(245, 235, 230))   # polar cap
    sh = Image.new('L', m.size, 0); ImageDraw.Draw(sh).ellipse((c - r * 0.6, c - r * 1.15, c + r * 1.6, c + r * 1.05), fill=150)
    shade = Image.new('RGBA', m.size, (10, 5, 20, 0)); shade.putalpha(Image.eval(sh.filter(ImageFilter.GaussianBlur(r * 0.25)), lambda v: v))
    mask = Image.new('L', m.size, 0); ImageDraw.Draw(mask).ellipse((c - r, c - r, c + r, c + r), fill=255)
    m.paste(shade, (0, 0), Image.composite(shade, Image.new('RGBA', m.size), mask).split()[3])
    im.alpha_composite(m, (int(x - c), int(y - c)))

def item(im, d, it, ts):
    """ts = seconds since the item's `at`"""
    if ts < 0: return
    k = it['type']; dur = it.get('dur', 0.5); u = ease(ts / dur) if dur else 1
    if k == 'text':
        size = it.get('size', 70); s = back(min(1, ts / 0.35)); f = F(size * (0.6 + 0.4 * s))
        for i, line in enumerate(it['t'].split('\n')):
            d.text((it.get('x', W / 2), it['y'] + i * size * 1.15), line, font=f, fill=C(it.get('color', 'ink')), anchor='mm',
                   stroke_width=it.get('stroke', 0), stroke_fill=PAL['bg'])
    elif k == 'mars':
        draw_mars(im, it['x'], it['y'] + (1 - u) * 60, it['r'] * (0.85 + 0.15 * u), it.get('glow', 0))
    elif k == 'line':
        pts = smooth([tuple(p) for p in it['pts']]) if it.get('smooth', True) else [tuple(p) for p in it['pts']]
        _, part = poly_at(pts, u)
        if len(part) > 1:
            if it.get('dash'): dashed(d, part, C(it.get('color', 'dim')), it.get('w', 6), it['dash'])
            else: d.line(part, fill=C(it.get('color', 'cyan')), width=it.get('w', 6), joint='curve')
        if it.get('label') and u > 0.9:
            lx, ly = it.get('lxy', pts[-1]); d.text((lx, ly), it['label'], font=F(40), fill=C(it.get('color', 'cyan')), anchor='mm')
    elif k == 'probe':
        pts = smooth([tuple(p) for p in it['path']]); p, part = poly_at(pts, u)
        if it.get('trail') and len(part) > 1: d.line(part, fill=C(it['trail']), width=5, joint='curve')
        draw_probe(im, p[0], p[1], it.get('s', 0.8), it.get('ang', 0))
    elif k == 'box':
        s = back(min(1, ts / 0.35)); x, y, w, h = it['x'], it['y'], it['w'] * s, it['h'] * s; col = C(it.get('color', 'cyan'))
        rr(d, (x - w / 2, y - h / 2, x + w / 2, y + h / 2), 26, PAL['bg'], outline=col, w=6)
        if s > 0.9:
            d.text((x, y - h * 0.18), it['t'], font=F(it.get('size', 44)), fill=PAL['ink'], anchor='mm')
            if it.get('sub'): d.text((x, y + h * 0.22), it['sub'], font=F(it.get('subsize', 64)), fill=col, anchor='mm')
    elif k == 'emoji':
        s = back(min(1, ts / 0.35)); e = emoji_img(it['e'], it.get('h', 120) * max(0.05, s))
        im.alpha_composite(e, (int(it['x'] - e.width / 2), int(it['y'] - e.height / 2)))
    elif k == 'coin':
        s = back(min(1, ts / 0.3)); r = it.get('r', 120) * max(0.05, s); x, y = it['x'], it['y']
        m = {'silver': ((205, 210, 220), (150, 155, 170)), 'copper': ((205, 120, 70), (150, 80, 45)), 'gold': ((240, 195, 70), (180, 135, 40))}[it.get('metal', 'silver')]
        d.ellipse((x - r - 5, y - r - 5, x + r + 5, y + r + 5), fill=INK)
        d.ellipse((x - r, y - r, x + r, y + r), fill=m[0], outline=m[1], width=max(2, int(r * 0.08)))
        d.ellipse((x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72), outline=m[1], width=max(1, int(r * 0.04)))
        if it.get('t') and s > 0.9:
            fs = r * 0.42
            while fs > 10 and d.textlength(it['t'], font=F(fs)) > r * 1.25: fs -= 2
            d.text((x, y), it['t'], font=F(fs), fill=m[1], anchor='mm')
    elif k == 'tower':
        # Su Song-style clock tower: platform, 3 tiers, roofs, armillary sphere, turning water wheel. `apart` 0..1 scatters the parts.
        x, base, h = it['x'], it['y'], it.get('h', 760); grow = ease(min(1, ts / 0.8))
        ap = 0 if 'apart_at' not in it else ease((ts - (it['apart_at'] - it.get('at', 0))) / 1.2)
        roof = C(it.get('roof', 'orange')); wood = (120, 70, 45); ink = PAL['ink']
        offs = [(-190, 60, -14), (200, 20, 10), (-170, -70, -8), (150, -40, 16), (250, -90, 0)]
        tiers = [(0.30, 0.26), (0.26, 0.22), (0.22, 0.2)]; y = base
        for i, (wf, hf) in enumerate(tiers):
            w, th = h * wf * 2 * grow, h * hf * grow; dx, dy, rot = [o * ap for o in offs[i]]
            box = (x - w / 2 + dx, y - th + dy, x + w / 2 + dx, y + dy)
            d.rectangle(box, fill=wood, outline=ink, width=4)
            for j in range(1, 4): d.line([(box[0] + (box[2] - box[0]) * j / 4, box[1] + 12), (box[0] + (box[2] - box[0]) * j / 4, box[3])], fill=(90, 50, 30), width=4)
            ry = box[1]; ov = w * 0.18
            d.polygon([(box[0] - ov, ry + 10), (box[2] + ov, ry + 10), (box[2] - w * 0.1, ry - th * 0.32), (box[0] + w * 0.1, ry - th * 0.32)], fill=roof, outline=INK)
            y = y - th - th * 0.32
        # armillary sphere on top
        dx, dy, _ = [o * ap for o in offs[4]]; r = h * 0.11 * grow; cx, cy = x + dx, y - r + dy
        gold = C('yellow')
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=gold, width=6)
        d.ellipse((cx - r, cy - r * 0.35, cx + r, cy + r * 0.35), outline=gold, width=5)
        d.ellipse((cx - r * 0.35, cy - r, cx + r * 0.35, cy + r), outline=gold, width=5)
        # water wheel bottom-left, turning
        dx, dy, _ = [o * ap for o in offs[3]]; wr = h * 0.15 * grow; wx, wy = x - h * 0.42 + dx * -0.6, base - wr - 10 - dy * 0.5
        d.ellipse((wx - wr, wy - wr, wx + wr, wy + wr), outline=C('cyan'), width=8)
        a0 = ts * (1.6 if ap < 0.05 else 0.2)
        for kk in range(8):
            a = a0 + kk * math.pi / 4
            d.line([(wx, wy), (wx + math.cos(a) * wr, wy + math.sin(a) * wr)], fill=C('cyan'), width=5)
        if ap < 0.05:   # falling water
            for kk in range(5):
                yy = wy - wr * 1.6 + ((ts * 260 + kk * 40) % (wr * 1.2))
                d.line([(wx - wr * 0.6, yy), (wx - wr * 0.6, yy + 22)], fill=C('cyan'), width=6)
    elif k == 'bridge':
        # suspension bridge side view: 2 towers, main cable, hangers, deck. mode still|wave|twist (amp px, hz),
        # `truss` draws a deep lattice deck, `fall_at` (scene seconds) drops the middle span into the water.
        x0, x1, y = it.get('x0', 70), it.get('x1', 1010), it['y']; th = it.get('tower_h', 330); grow = ease(min(1, ts / 0.7))
        mode = it.get('mode', 'still'); amp = it.get('amp', 30) * ease(min(1, ts / 1.5)); hz = it.get('hz', 0.6)
        steel, ink = C(it.get('color', 'dim')), PAL['ink']; dh = it.get('deck_h', 16)
        ta, tb = x0 + (x1 - x0) * 0.2, x0 + (x1 - x0) * 0.8
        fall = None if 'fall_at' not in it else ts - (it['fall_at'] - it.get('at', 0))
        if fall is not None and fall > 0: amp *= max(0.0, 1 - fall * 1.5)   # motion dies once the span is gone
        if it.get('water', True):
            wy = y + 150
            for j in range(3):
                pts = [(xx, wy + j * 34 + 8 * math.sin(xx / 60 + ts * 2 + j)) for xx in range(0, W + 20, 20)]
                d.line(pts, fill=C('cyan'), width=4)
        for tx in (ta, tb):   # towers
            top = y - th * grow; d.rectangle((tx - 14, top, tx + 14, y + 140), fill=steel, outline=ink, width=3)
            for q in (0.3, 0.65): d.line([(tx - 14, y - th * q * grow), (tx + 14, y - th * q * grow)], fill=ink, width=3)
        def off(xx):
            s = (xx - ta) / (tb - ta)
            if mode == 'wave': return amp * math.sin(math.pi * 2 * s) * math.sin(2 * math.pi * hz * ts) if 0 < s < 1 else 0, 0
            if mode == 'twist':
                a = amp * math.sin(math.pi * 2 * s) * math.sin(2 * math.pi * hz * ts) if 0 < s < 1 else 0
                return 0, a
            return 0, 0
        broken = fall is not None and fall >= 0
        xs = list(range(int(x0), int(x1) + 1, 12))
        def gone(xx): return broken and ta + (tb - ta) * 0.12 < xx < tb - (tb - ta) * 0.12
        # main cable (sags between towers, straight to anchors outside)
        cab = []
        for xx in xs:
            if xx < ta: cy = (y - th * grow) + (th * grow - 20) * (ta - xx) / (ta - x0)
            elif xx > tb: cy = (y - th * grow) + (th * grow - 20) * (xx - tb) / (x1 - tb)
            else: s = (xx - ta) / (tb - ta); cy = (y - th * grow) + (th * grow - 40) * 4 * s * (1 - s)
            cab.append((xx, cy + (off(xx)[0] * 0.5 if not broken else 0)))
        d.line(cab, fill=ink, width=5, joint='curve')
        top_e, bot_e = [], []
        for xx in xs:
            v, tw = off(xx)
            if broken and gone(xx): top_e.append(None); bot_e.append(None); continue
            top_e.append((xx, y + v - dh / 2 - tw)); bot_e.append((xx, y + v + dh / 2 + tw))
        for i, xx in enumerate(xs[::3]):   # hangers
            j = i * 3
            if top_e[j] and ta < xx < tb: d.line([cab[j], top_e[j]], fill=ink, width=2)
        segs, cur = [], []
        for a, b in zip(top_e, bot_e):
            if a is None:
                if cur: segs.append(cur); cur = []
            else: cur.append((a, b))
        if cur: segs.append(cur)
        dcol = C(it.get('deck', 'yellow'))
        for sg in segs:
            if len(sg) < 2: continue
            poly = [p[0] for p in sg] + [p[1] for p in sg][::-1]; d.polygon(poly, fill=dcol, outline=INK)
            if it.get('truss'):
                tdh = it.get('truss_h', 60)
                for (a, b), (a2, b2) in zip(sg[::3], sg[3::3]):
                    d.line([a, (a2[0], b2[1] + tdh)], fill=steel, width=3); d.line([(a[0], b[1] + tdh), (a2[0], b2[1] + tdh)], fill=steel, width=3)
                    d.line([(a[0], a[1]), (a[0], b[1] + tdh)], fill=steel, width=3)
        if broken:   # falling pieces
            g = fall; cx0, cx1 = ta + (tb - ta) * 0.12, tb - (tb - ta) * 0.12; n = 5
            for p_ in range(n):
                px = cx0 + (cx1 - cx0) * (p_ + 0.5) / n; py = y + 0.5 * 2200 * g * g * (0.8 + 0.08 * p_)
                if py > y + 175: continue
                L = (cx1 - cx0) / n * 0.9; ang = (p_ - 2) * 0.5 * min(1, g * 2)
                dx, dy = math.cos(ang) * L / 2, math.sin(ang) * L / 2
                d.line([(px - dx, py - dy), (px + dx, py + dy)], fill=dcol, width=dh)
            if 0.15 < g < 1.2:
                for p_ in range(9): sx = cx0 + (cx1 - cx0) * p_ / 8; sh = 120 * math.sin(math.pi * min(1, (g - 0.15) / 1.0)); d.line([(sx, y + 160), (sx + (p_ - 4) * 6, y + 160 - sh)], fill=(220, 240, 255), width=8)
    elif k == 'bar':
        L = it['len'] * u; col = C(it.get('color', 'orange'))
        rr(d, (it['x'], it['y'] - it['h'] / 2, it['x'] + max(it['h'], L), it['y'] + it['h'] / 2), it['h'] / 2, col)
        if it.get('t') and u > 0.6:
            d.text((it['x'] + max(it['h'], L) + 24, it['y']), it['t'], font=F(46), fill=col, anchor='lm')
    elif k == 'quiz':
        d.text((W / 2, it.get('y', 330)), it['q'], font=F(76), fill=PAL['ink'], anchor='mm')
        for i, o in enumerate(it['options']):
            oy = it.get('y', 330) + 190 + i * 170; s = back(min(1, (ts - 0.15 * i) / 0.35))
            if s <= 0: continue
            rev = it.get('reveal') is not None and ts >= it['reveal'] - it['at']
            right = i == it['answer']
            col = (PAL['green'] if right else (70, 80, 100)) if rev else PAL['cyan']
            fill = (20, 70, 45) if rev and right else PAL['bg']
            hw = 400 * s
            rr(d, (W / 2 - hw, oy - 65, W / 2 + hw, oy + 65), 65, fill, outline=col, w=6)
            d.text((W / 2 - hw + 70, oy), 'ABC'[i], font=F(56), fill=col, anchor='mm')
            d.text((W / 2 + 30, oy), o, font=F(54), fill=PAL['ink'] if (not rev or right) else (110, 120, 140), anchor='mm')

def caption(d, txt, t_in):
    if not txt: return
    s = back(min(1, t_in / 0.18)); size = int(68 * (0.8 + 0.2 * s))
    words = txt.split(); lines = []; cur = ''
    for w_ in words:
        if d.textlength((cur + ' ' + w_).strip(), font=F(size)) > 900: lines.append(cur); cur = w_
        else: cur = (cur + ' ' + w_).strip()
    lines.append(cur)
    for i, ln in enumerate(lines):
        y = 1290 + (i - (len(lines) - 1) / 2) * size * 1.15
        d.text((W / 2, y), ln.upper(), font=F(size), fill=(255, 255, 255), anchor='mm', stroke_width=8, stroke_fill=(5, 10, 25))

def chunks(text, n=3):
    w = text.split(); return [' '.join(w[i:i + n]) for i in range(0, len(w), n)]

# ---------------- timeline ----------------
def plan(story, voice_on=True):
    import tts
    v = story.get('voice', 'af_heart'); t = 0.4; scenes = []; speech = []
    for sc in story['scenes']:
        a = tts.say(sc['say'], voice=v, speed=story.get('speed', 1.12)) if voice_on else np.zeros(int(SR * len(sc['say'].split()) * 0.33))
        sd = len(a) / SR
        # captions: chunks timed by character share of the speech
        ch = chunks(sc['say'], sc.get('chunk', 3)); tot = sum(len(c) + 2 for c in ch); acc = 0; caps = []
        for c in ch: caps.append((t + sd * acc / tot, c)); acc += len(c) + 2
        dur = sd + 0.35 + sc.get('hold', 0) + (3.0 if sc.get('timer') else 0)
        scenes.append({'sc': sc, 't0': t, 'dur': dur, 'speech_end': t + sd, 'caps': caps})
        speech.append((t, a)); t += dur
    return scenes, speech, t + 0.3

def frame(story, BG, scenes, t):
    im = BG.copy(); d = ImageDraw.Draw(im)
    S = next((s for s in scenes if s['t0'] <= t < s['t0'] + s['dur']), scenes[-1]); sc = S['sc']; ts = t - S['t0']
    # carry items from earlier scenes when `keep` is set
    for it in sc.get('items', []): item(im, d, it, ts - it.get('at', 0))
    # series tag
    tag = story.get('tag', 'FAILURE MODE')
    tw = d.textlength(tag, font=F(34)); rr(d, (W / 2 - tw / 2 - 26, 118, W / 2 + tw / 2 + 26, 178), 30, PAL['orange'])
    d.text((W / 2, 148), tag, font=F(34), fill=INK, anchor='mm')
    # timer
    if sc.get('timer'):
        tt = t - S['speech_end'] - 0.2
        if 0 <= tt < 3.0:
            n = 3 - int(tt); cx, cy, r = W / 2, 1060, 80
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=PAL['bg'], outline=PAL['dim'], width=8)
            d.arc((cx - r, cy - r, cx + r, cy + r), -90, -90 + 360 * (1 - (tt % 1)), fill=PAL['yellow'], width=12)
            d.text((cx, cy), str(n), font=F(90), fill=PAL['ink'], anchor='mm')
    # caption (only while speaking)
    if t < S['speech_end'] + 0.15:
        cur = [c for c in S['caps'] if c[0] <= t]
        if cur: caption(d, cur[-1][1], t - cur[-1][0])
    # stick man
    mood = 'point'
    for at, m in sc.get('stick', []):
        if ts >= at: mood = m
    if sc.get('timer') and S['speech_end'] <= t < S['speech_end'] + 3.2: mood = 'nervous' if t > S['speech_end'] + 2.2 else 'think'
    if story.get('stickman', False): stick(d, 170, 1660, 270, mood, t)   # off by default (user request 2026-11-29)
    if sc.get('bubble') and ts >= sc['bubble'][0]:
        from quiz import bubble
        bubble(d, 520, 1400, sc['bubble'][1], 44) if story.get('stickman', False) else bubble(d, W / 2, 1450, sc['bubble'][1], 52)
    return im

# ---------------- audio ----------------
def audio(story, scenes, speech, total, path):
    n = int(SR * (total + 0.5)); music = np.zeros(n); sfx = np.zeros(n); voice = np.zeros(n)
    st = story.get('music', {}); root = st.get('root', 110); bpm = st.get('bpm', 92); beat = 60 / bpm
    tt = np.arange(n) / SR
    # low drone pad (two detuned saws, filtered by averaging) + slow pulse
    chord = [root, root * 1.5, root * 2 * 2 ** (3 / 12)]
    for f in chord:
        music += 0.05 * np.sin(2 * np.pi * f * tt + 0.3 * np.sin(2 * np.pi * 0.2 * tt)) + 0.03 * np.sin(2 * np.pi * f * 1.003 * tt)
    music *= 0.7 + 0.3 * np.sin(2 * np.pi * tt / (beat * 8)) ** 2
    t = 0; k = 0
    while t < total:
        add(music, tone(root / 2, 0.4, 0.35, 10), t)
        if k % 2: add(music, np.random.randn(int(SR * 0.03)) * 0.02, t + beat / 2)
        arp = [2, 3, 4, 3][k % 4]; add(music, tone(root * arp, beat * 0.8, 0.035, 4), t + beat / 2)
        t += beat; k += 1
    for S in scenes:
        add(sfx, np.random.randn(int(SR * 0.3)) * np.linspace(0.12, 0, int(SR * 0.3)), S['t0'])   # whoosh on scene cut
        if S['sc'].get('timer'):
            for j in range(3): add(sfx, tone(1500, 0.06, 0.3, 60), S['speech_end'] + 0.2 + j)
        for it in S['sc'].get('items', []):
            if it['type'] == 'quiz' and it.get('reveal') is not None:
                at = S['t0'] + it['reveal']
                add(sfx, tone(1046.5, 0.8, 0.25, 4) + tone(1568, 0.8, 0.16, 4), at)
            if it.get('sfx') == 'boom': add(sfx, tone(60, 1.2, 0.6, 3) + np.random.randn(int(SR * 1.2)) * np.exp(-np.arange(int(SR * 1.2)) / SR * 4) * 0.15, S['t0'] + it.get('at', 0) + it.get('dur', 0))
            if it.get('sfx') == 'blip': add(sfx, tone(880, 0.12, 0.2, 20), S['t0'] + it.get('at', 0))
    for at, a in speech: add(voice, a, at)
    env = np.convolve((np.abs(voice) > 0.02).astype(float), np.ones(int(SR * 0.25)) / int(SR * 0.25), 'same')
    music *= 1 - 0.75 * np.clip(env * 3, 0, 1)
    fade = np.ones(n); fl = int(SR * 1.0); fade[-fl:] = np.linspace(1, 0, fl)
    mix = (music * 0.3 + sfx * 0.6) * fade + voice   # BGM kept low (user request 2026-11-29)
    mix = np.clip(mix / max(1e-6, np.abs(mix).max() / 0.9), -1, 1)
    with wave.open(path, 'w') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((mix * 32767).astype(np.int16).tobytes())

def main(spec, out, still=None):
    story = json.load(open(spec)); BG = build_bg(story)
    scenes, speech, total = plan(story)
    if still:
        for x in still: frame(story, BG, scenes, min(x, total - 0.01)).convert('RGB').save(f'{out}_{x}.jpg', quality=80)
        print('total', round(total, 1), [round(s['t0'], 1) for s in scenes]); return
    wav = out + '.wav'; audio(story, scenes, speech, total, wav)
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                          '-i', wav, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k',
                          '-shortest', '-movflags', '+faststart', out], stdin=subprocess.PIPE)
    for i in range(int(total * FPS)): p.stdin.write(frame(story, BG, scenes, i / FPS).convert('RGB').tobytes())
    p.stdin.close(); p.wait(); os.remove(wav); print(out, round(total, 1), 's')

if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], [float(x) for x in sys.argv[3].split(',')] if len(sys.argv) > 3 else None)
