"""Музыка (120 BPM, минимал-электроника) и звуковые эффекты для ролика «Новая Эра». Пишет music.wav и sfx.wav (48 кГц, стерео)."""
import numpy as np, wave, sys
SR = 48000; DUR = 60.0; N = int(SR * DUR)
BPM = 120; BEAT = 60 / BPM; BAR = BEAT * 4
rng = np.random.default_rng(7)
out = sys.argv[1] if len(sys.argv) > 1 else '.'

def t_(d): return np.arange(int(d * SR)) / SR
def add(buf, x, at, gain=1.0, pan=0.0):
    i = int(at * SR); j = min(N, i + len(x))
    if i >= N or j <= i: return
    l = np.cos((pan + 1) * np.pi / 4); r = np.sin((pan + 1) * np.pi / 4)
    buf[i:j, 0] += x[:j - i] * gain * l * 1.414; buf[i:j, 1] += x[:j - i] * gain * r * 1.414
def onepole_lp(x, fc):
    a = np.exp(-2 * np.pi * fc / SR); y = np.empty_like(x); s = 0.0
    for k in range(len(x)): s = (1 - a) * x[k] + a * s; y[k] = s
    return y
def hp(x, fc): return x - onepole_lp(x, fc)

# --- instruments ---
def kick():
    t = t_(0.42); f = 45 + 95 * np.exp(-t * 28); ph = 2 * np.pi * np.cumsum(f) / SR
    return np.sin(ph) * np.exp(-t * 7.5) + 0.35 * np.exp(-t * 180) * rng.standard_normal(len(t)) * 0.3
def hat(d=0.06, dec=70):
    t = t_(d); n = rng.standard_normal(len(t)); return hp(n, 7000) * np.exp(-t * dec)
def clap():
    t = t_(0.25); n = hp(rng.standard_normal(len(t)), 1200)
    env = np.exp(-t * 22) * (1 + 0.6 * np.exp(-((t - 0.012) ** 2) / 1e-5) + 0.5 * np.exp(-((t - 0.024) ** 2) / 1e-5))
    return n * env * 0.8 + np.sin(2 * np.pi * 190 * t) * np.exp(-t * 30) * 0.3
def saw(f, d):
    t = t_(d); x = np.zeros(len(t))
    for k in range(1, 14): x += np.sin(2 * np.pi * f * k * t) / k * (1 if k < 8 else 0.5)
    return x * 0.55
def pluck(f, d=0.22):
    t = t_(d); x = (np.sin(2 * np.pi * f * t) + 0.4 * np.sin(2 * np.pi * 2 * f * t) + 0.15 * np.sin(2 * np.pi * 3 * f * t))
    return x * np.exp(-t * 14) * np.minimum(1, t * 400)
def pad(freqs, d):
    t = t_(d); x = np.zeros(len(t))
    for f in freqs:
        for det in (-0.12, 0.12):
            x += np.sin(2 * np.pi * f * (1 + det / 100) * t) + 0.3 * np.sin(2 * np.pi * 2 * f * (1 + det / 100) * t)
    env = np.minimum(1, t / 0.6) * np.minimum(1, (d - t) / 0.4)
    return x * env / len(freqs) * 0.5

def hz(n): return 440 * 2 ** ((n - 69) / 12)
# Am - F - C - G (midi roots)
PROG = [(45, [57, 60, 64]), (41, [53, 57, 60]), (48, [55, 60, 64]), (43, [55, 59, 62])]

music = np.zeros((N, 2)); kickenv = np.ones(N)
DROP = (47.0, 48.0)  # тишина под «бум» на Стоп
def in_drop(x): return DROP[0] <= x < DROP[1]

# intro: пад + нарастающий шум 0–4 с
for b in range(2):
    root, ch = PROG[b]; add(music, pad([hz(n) for n in ch], BAR + 0.05), b * BAR, 0.32)
t = t_(4.0); riser = hp(rng.standard_normal(len(t)), 2500) * (t / 4) ** 3 * 0.25
add(music, riser, 0.0, 1.0)

# основная часть 4–60
nb = int((DUR - 4) / BEAT)
for i in range(nb):
    at = 4 + i * BEAT
    if in_drop(at): continue
    final_soft = at >= 58.5
    add(music, kick(), at, 0.95 if not final_soft else 0.5)
    k0 = int(at * SR); L = int(0.32 * SR); env = 1 - 0.75 * np.exp(-np.arange(L) / SR * 9)
    kickenv[k0:k0 + L] = np.minimum(kickenv[k0:k0 + L], env[:max(0, min(L, N - k0))])
    add(music, hat(), at + BEAT / 2, 0.22, 0.25)
    add(music, hat(0.03, 140), at + BEAT / 4, 0.07, -0.3); add(music, hat(0.03, 140), at + 3 * BEAT / 4, 0.07, -0.3)
    if i % 2 == 1 and at >= 10: add(music, clap(), at, 0.32, 0.05)

bass = np.zeros(N); arp = np.zeros((N, 2)); pads = np.zeros((N, 2))
for b in range(int((DUR - 4) / BAR) + 1):
    at = 4 + b * BAR; root, ch = PROG[b % 4]
    if at >= DUR: break
    add(pads, pad([hz(n) for n in ch], BAR + 0.05), at, 0.22)
    for s in range(8):  # бас восьмыми
        x = at + s * BEAT / 2
        if in_drop(x) or x >= DUR: continue
        seg = saw(hz(root - 12 if s % 2 == 0 else root), BEAT / 2 * 0.9)
        seg *= np.minimum(1, np.arange(len(seg)) / 200) * np.exp(-np.arange(len(seg)) / SR * 3)
        i0 = int(x * SR); j0 = min(N, i0 + len(seg)); bass[i0:j0] += seg[:j0 - i0]
    if at >= 15:  # арпеджио шестнадцатыми с 15 с
        notes = ch + [ch[1] + 12, ch[2] + 12, ch[0] + 12, ch[2], ch[1]]
        for s in range(16):
            x = at + s * BEAT / 4
            if in_drop(x) or x >= DUR: continue
            add(arp, pluck(hz(notes[s % len(notes)] + 12)), x, 0.07, 0.5 if s % 2 else -0.5)
bass = onepole_lp(bass, 420) * 0.32
bass *= kickenv; pads *= kickenv[:, None] ** 0.6   # сайдчейн от бочки
music[:, 0] += bass; music[:, 1] += bass
music += pads * 0.9 + arp
# финальное затухание
fade = np.ones(N); fs = int(58.2 * SR); fade[fs:] = np.linspace(1, 0, N - fs) ** 1.5
music *= fade[:, None]

# --- SFX ---
sfx = np.zeros((N, 2))
def tap():
    t = t_(0.06); return (np.sin(2 * np.pi * 1800 * t) * 0.5 + hp(rng.standard_normal(len(t)), 3000) * 0.4) * np.exp(-t * 90)
def ding(f=1318.5):
    t = t_(1.2); x = sum(a * np.sin(2 * np.pi * f * m * t) * np.exp(-t * d) for a, m, d in [(1, 1, 3.5), (.45, 2.01, 5), (.25, 3.0, 7), (.15, 4.2, 9)])
    return x * np.minimum(1, t * 800) * 0.5
def pop():
    t = t_(0.12); f = 500 + 900 * np.exp(-t * 40); return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 30) * 0.6
def boom():
    t = t_(2.2); f = 30 + 70 * np.exp(-t * 6); x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 1.6)
    n = onepole_lp(rng.standard_normal(len(t)), 300) * np.exp(-t * 4) * 2
    return np.tanh((x + n) * 1.6) * 0.9
def whoosh(d=0.45):
    t = t_(d); n = rng.standard_normal(len(t)); env = np.sin(np.pi * t / d) ** 2
    lo = onepole_lp(n, 900); hi = hp(n, 2500)
    return (lo * 0.6 + hi * 0.35 * (t / d)) * env * 0.5
def hit():
    t = t_(1.5); x = np.sin(2 * np.pi * 55 * t) * np.exp(-t * 3) + hp(rng.standard_normal(len(t)), 4000) * np.exp(-t * 6) * 0.3
    return x * 0.7
F = lambda f: f / 30
for f in [120, 300, 450, 630, 840, 1020, 1230, 1410, 1590]:
    add(sfx, whoosh(), F(f) - 0.3, 0.45)
add(sfx, hit(), F(46), 0.6)          # вспышка «ЭРА»
for f in [334, 488, 652, 690, 715, 760, 1256, 1340]: add(sfx, tap(), F(f), 0.5)
for x in range(4): add(sfx, tap() * 0.5, F(306 + 5 * x), 0.25)  # ввод суммы
for x in range(3): add(sfx, tap() * 0.5, F(457 + 6 * x), 0.25)  # ввод цифр отчёта
add(sfx, ding(1046.5), F(373), 0.35)  # новая строка в истории
add(sfx, ding(), F(511), 0.45)        # отчёт сдан
add(sfx, ding(1568), F(604), 0.3)     # точки «сдан»
add(sfx, pop(), F(780), 0.6)          # фото в чате
add(sfx, ding(1318.5), F(1258), 0.3)  # одобрено
add(sfx, pop(), F(1342), 0.4)         # «Пишет»
add(sfx, tap(), F(1434), 0.6); add(sfx, boom(), F(1436), 0.9)  # Стоп
add(sfx, hit(), F(1626), 0.5)         # финальный логотип
add(sfx, ding(1760), F(1640), 0.25)   # кнопка

def write(path, x, peak=0.89):
    m = np.max(np.abs(x)); x = x / m * peak if m > 0 else x
    d = (np.clip(x, -1, 1) * 32767).astype('<i2')
    w = wave.open(path, 'wb'); w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(d.tobytes()); w.close()
write(out + '/music.wav', music, 0.7)
write(out + '/sfx.wav', sfx, 0.85)
print('ok')
