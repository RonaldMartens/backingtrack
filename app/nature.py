"""Natuurgeluid voor de meditatiemodus: regen, zee en wind, opgebouwd uit losse gebeurtenissen.

Niet één laag gefilterde ruis, maar zoals het in het echt klinkt:
- Regen: een zachte ondergrond van verre regen, daarboven duizenden piepkleine tikjes en twee vaste druppelaars
  (doffe druppels op nat hout) die bijna regelmatig tikken. De bui wordt langzaam harder en zachter.
- Zee: golven die geleidelijk aanrollen (de klank gaat langzaam open, van dof gerommel naar vol ruisen) en lang
  uitlopen; ze overlappen, dus het water rolt door. Elke golf is anders van grootte, plaats en tempo.
- Wind: vlagen die aanzwellen en wegebben; in een vlaag wordt de wind helderder, ruisen de bladeren en
  kan hij zacht gaan huilen (smalbandige tonen die met de vlaag mee omhoog gaan).

Alles wordt in blokken gemaakt (ook voor 60 minuten snel en zuinig), met een 'staart' die naar het volgende blok
overloopt, zodat golven en druppels die over een blokgrens vallen gewoon doorklinken.
"""
from __future__ import annotations

import math
from typing import Callable

import numpy as np

from .config import SAMPLE_RATE as SR

TAU = 2 * np.pi


# ---------------------------------------------------------------- bouwstenen

def _lp(f, fc, order=2):
    return 1.0 / np.sqrt(1.0 + (f / fc) ** (2 * order))


def _hp(f, fc, order=2):
    return 1.0 / np.sqrt(1.0 + (fc / f) ** (2 * order))


def _colored(rng, n: int, shape: Callable, channels: int = 2, corr: float = 0.35) -> np.ndarray:
    """Naadloze lus gekleurde ruis (circulaire FFT), RMS 1, deels gedeeld tussen de kanalen."""
    f = np.maximum(np.fft.rfftfreq(n, 1 / SR), 1.0)
    h = shape(f)
    h[0] = 0
    base = rng.standard_normal(n)
    out = np.empty((n, channels), np.float32)
    for c in range(channels):
        x = math.sqrt(corr) * base + math.sqrt(1 - corr) * rng.standard_normal(n)
        y = np.fft.irfft(np.fft.rfft(x) * h, n)
        out[:, c] = y / np.sqrt(np.mean(y ** 2))
    return out if channels > 1 else out[:, 0]


def _seg(loop: np.ndarray, start: int, n: int) -> np.ndarray:
    return np.take(loop, np.arange(start, start + n) % len(loop), axis=0)


def _pan(p):
    th = (np.clip(p, -1, 1) + 1) * (np.pi / 4)
    return np.cos(th) * math.sqrt(2), np.sin(th) * math.sqrt(2)


def _smooth(x: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return x
    c = np.cumsum(np.concatenate([[0.0], x]))
    y = (c[k:] - c[:-k]) / k
    return np.concatenate([np.full(k - 1, y[0]), y]).astype(np.float32)


def _crackle(rng, n: int, grain_ms: float, sharpness: float) -> np.ndarray:
    """Korrelige amplitudemodulatie (gemiddeld 1): knisperend schuim, ritselende bladeren."""
    g = max(1, int(grain_ms * SR / 1000))
    v = rng.random(n // g + 2) ** sharpness
    v /= max(float(v.mean()), 1e-6)
    return _smooth(np.repeat(v, g)[:n].astype(np.float64), max(1, g // 2))


class _Drift:
    """Langzaam, vloeiend toevalsverloop (tweetraps Ornstein-Uhlenbeck), gemiddeld 0, spreiding ±1."""
    RATE = 20.0

    def __init__(self, rng, tau: float):
        self.rng = rng
        self.a = math.exp(-1.0 / (tau * self.RATE))
        self.b = math.sqrt(1 - self.a ** 2)
        self.norm = math.sqrt((1 + self.a ** 2) / (1 - self.a ** 2))
        self.x = float(rng.standard_normal())
        self.y = self.x * self.norm
        self.vals: list[float] = []

    def at(self, t: np.ndarray) -> np.ndarray:
        need = int(float(np.max(t)) * self.RATE) + 3
        if need > len(self.vals):
            e = self.rng.standard_normal(need - len(self.vals))
            a, b, x, y = self.a, self.b, self.x, self.y
            for v in e:
                x = a * x + b * v
                y = a * y + b * x
                self.vals.append(y / self.norm)
            self.x, self.y = x, y
        return np.interp(t * self.RATE, np.arange(len(self.vals)), self.vals)


def _scatter(buf: np.ndarray, starts: np.ndarray, bank: np.ndarray, kid: np.ndarray,
             amp: np.ndarray, pan: np.ndarray) -> None:
    """Tel veel korte klankjes (uit een bank) in één keer op in buf: geen Python-lus per druppel."""
    if len(starts) == 0:
        return
    k = bank.shape[1]
    lo = int(starts.min())
    hi = int(starts.max()) + k
    idx = (starts[:, None] - lo + np.arange(k)).ravel()
    w = bank[kid] * amp[:, None]
    gl, gr = _pan(pan)
    buf[lo:hi, 0] += np.bincount(idx, (w * gl[:, None]).ravel(), minlength=hi - lo).astype(np.float32)
    buf[lo:hi, 1] += np.bincount(idx, (w * gr[:, None]).ravel(), minlength=hi - lo).astype(np.float32)


def _poisson(rng, n: int, rate: np.ndarray, rate_max: float) -> np.ndarray:
    """Willekeurige starttijden (in samples) met een dichtheid die meebeweegt met `rate` (per seconde)."""
    cnt = rng.poisson(rate_max * n / SR)
    pos = np.sort(rng.integers(0, n, cnt))
    return pos[rng.random(cnt) < rate[pos] / rate_max]


def _norm_peak(x: np.ndarray) -> np.ndarray:
    return (x / (np.max(np.abs(x)) or 1.0)).astype(np.float32)


# ---------------------------------------------------------------- basis

class _Layer:
    TAIL = 1.0       # seconden die een gebeurtenis maximaal over de blokgrens mag doorklinken

    def __init__(self, seed: int):
        self.seed = seed
        self.tail = int(self.TAIL * SR)
        self._build(np.random.default_rng(seed))
        self.gain = 1.0
        self._reset()
        x = self._raw(int(self.CALIBRATE * SR))
        self.gain = 1.0 / max(float(np.sqrt(np.mean(x ** 2))), 1e-6)
        self._reset()

    CALIBRATE = 40.0

    def _reset(self) -> None:
        self.rng = np.random.default_rng(self.seed + 101)
        self.pos = 0
        self.carry = np.zeros((self.tail, 2), np.float32)
        self._start()

    def _raw(self, n: int) -> np.ndarray:
        buf = np.zeros((n + self.tail, 2), np.float32)
        buf[:self.tail] += self.carry
        self._render(buf, self.pos, n)
        self.carry = buf[n:].copy()
        self.pos += n
        return buf[:n]

    def read(self, n: int) -> np.ndarray:
        return self._raw(n) * self.gain

    # door subklassen in te vullen
    def _build(self, rng) -> None: ...
    def _start(self) -> None: ...
    def _render(self, buf: np.ndarray, s0: int, n: int) -> None: ...


# ---------------------------------------------------------------- regen

class Rain(_Layer):
    TAIL = 0.6
    CALIBRATE = 150.0

    def _build(self, rng) -> None:
        self.hiss = _colored(rng, 1 << 21, lambda f: _hp(f, 380, 2) * _lp(f, 9000, 2) * (f / 1000) ** -0.25,
                             corr=0.2)
        # piepkleine tikjes (de 'textuur' van dichte regen)
        k = int(0.006 * SR)
        t = np.arange(k) / SR
        f = np.fft.rfftfreq(k * 4, 1 / SR)
        micro = []
        for _ in range(48):
            x = rng.standard_normal(k) * np.exp(-t / rng.uniform(0.0004, 0.0014))
            fc = rng.uniform(2500, 8000)
            h = np.exp(-(np.log(np.maximum(f, 1) / fc) ** 2) / (2 * 0.45 ** 2))
            micro.append(_norm_peak(np.fft.irfft(np.fft.rfft(x, k * 4) * h)[:k]))
        self.micro = np.array(micro)
        # vaste druppelaars: eigen klank, eigen plek, bijna regelmatig
        self.drip_srcs = []
        for pan in rng.permutation([-0.6, 0.45]):
            bank = [self._thud(rng) for _ in range(5)]
            period = rng.uniform(0.9, 2.4)
            self.drip_srcs.append({"bank": np.array(bank), "pan": float(pan), "period": period,
                                   "amp": rng.uniform(0.3, 0.45)})

    @staticmethod
    def _thud(rng, length=0.12) -> np.ndarray:
        """Doffe druppel op nat hout of steen: zachte tik zonder 'plop'."""
        k = int(length * SR)
        t = np.arange(k) / SR
        x = rng.standard_normal(k) * np.exp(-t / rng.uniform(0.003, 0.006))
        f = np.maximum(np.fft.rfftfreq(k, 1 / SR), 1)
        x = np.fft.irfft(np.fft.rfft(x) * _hp(f, 250, 1) * _lp(f, rng.uniform(1800, 2600), 2), k)
        return _norm_peak(x)

    def _start(self) -> None:
        r = self.rng
        self.inten_slow, self.inten_fast = _Drift(r, 75.0), _Drift(r, 9.0)
        for s in self.drip_srcs:
            s["next"] = int(r.uniform(0.2, 2.0) * s["period"] * SR)
            s["drift"] = _Drift(r, 40.0)

    def _render(self, buf, s0, n) -> None:
        r = self.rng
        t = (s0 + np.arange(n)) / SR
        inten = np.clip(0.62 + 0.22 * self.inten_slow.at(t) + 0.12 * self.inten_fast.at(t), 0.25, 1.0)
        buf[:n] += _seg(self.hiss, s0, n) * (0.075 * inten ** 1.4)[:, None].astype(np.float32)

        ev = np.zeros_like(buf)
        # dichte textuur
        st = _poisson(r, n, 380 * inten, 380)
        _scatter(ev, st, self.micro, r.integers(0, len(self.micro), len(st)),
                 0.22 * 10 ** (-r.uniform(0, 1.4, len(st))), r.uniform(-0.95, 0.95, len(st)))
        # vaste druppelaars: bijna regelmatig, soms een dubbele druppel of eentje die uitblijft
        for s in self.drip_srcs:
            bank = s["bank"]
            starts, kids, amps = [], [], []
            while s["next"] < s0 + n:
                off = s["next"] - s0
                starts.append(off)
                kids.append(int(r.integers(0, len(bank))))
                amps.append(s["amp"] * 10 ** (r.normal(0, 0.08)))
                i = inten[min(off, n - 1)]
                period = s["period"] * (1 + 0.15 * float(s["drift"].at(np.array([(s0 + off) / SR]))[0]))
                period /= math.sqrt(i / 0.62)
                dt = period * (1 + r.normal(0, 0.05))
                u = r.random()
                if u < 0.05:
                    dt = r.uniform(0.12, 0.25)                 # dubbele druppel
                elif u < 0.10:
                    dt += period                               # een druppel blijft uit
                s["next"] += max(int(0.08 * SR), int(dt * SR))
            if starts:
                _scatter(ev, np.array(starts), bank, np.array(kids), np.array(amps),
                         np.full(len(starts), s["pan"]))
        # een beetje ruimte: korte, gekruiste reflecties
        for d_ms, g in ((11, 0.22), (17, 0.16), (29, 0.10), (43, 0.06)):
            d = int(d_ms * SR / 1000)
            ev[d:, 0] += g * ev[:-d, 1]
            ev[d:, 1] += g * ev[:-d, 0]
        buf += ev


# ---------------------------------------------------------------- zee

class Ocean(_Layer):
    """Aanrollende golven. Elke golf zwelt in enkele seconden geleidelijk aan terwijl de klank langzaam opengaat
    (een filter dat meeloopt: eerst dof gerommel, op de top het volle ruisen), en loopt daarna lang en zacht uit,
    waarbij het hoge 'wassen' van het water het langst blijft hangen. Golven overlappen, dus het rolt door."""
    TAIL = 38.0
    CALIBRATE = 90.0
    FRAME, HOP = 2048, 1024

    def _build(self, rng) -> None:
        n = 1 << 21
        self.water = _colored(rng, n, lambda f: _hp(f, 35, 2) * _lp(f, 15000, 2) * (f / 500) ** -0.35, corr=0.35)
        self.low = _colored(rng, n, lambda f: _hp(f, 25, 2) * _lp(f, 220, 2), corr=0.6)
        self.freqs = np.fft.rfftfreq(self.FRAME, 1 / SR)
        self.win = np.sqrt(np.hanning(self.FRAME + 1)[:-1]).astype(np.float32)   # sqrt-Hann, 50% overlap: perfecte reconstructie
        self.f32 = self.freqs.astype(np.float32)[None, :]
        self.hp_wash = (_hp(np.maximum(self.freqs, 1), 2500, 2) * 0.6).astype(np.float32)[None, :]

    def _start(self) -> None:
        self.swell = _Drift(self.rng, 120.0)
        self.next_wave = int(self.rng.uniform(0.0, 2.0) * SR)

    @staticmethod
    def _bell(t, tp, rise, fall, p=1.6):
        """Gladde, scheve klok: top 1 op tp, zonder knik (afgeleide 0 op de top)."""
        up = np.exp(-(np.maximum(tp - t, 0) / rise) ** 2)
        down = np.exp(-(np.maximum(t - tp, 0) / fall) ** p)
        return (up * down).astype(np.float32)

    def _filtered(self, x: np.ndarray, fc: np.ndarray, wash: np.ndarray) -> np.ndarray:
        """Meelopend laagdoorlaatfilter (STFT): fc en 'wash' per frame."""
        F, H = self.FRAME, self.HOP
        L = len(x)
        nf = L // H + 1
        pad = np.zeros((nf * H + F, x.shape[1]), np.float32)
        pad[F // 2:F // 2 + L] = x
        idx = H * np.arange(nf)[:, None] + np.arange(F)
        q = (self.f32 / fc.astype(np.float32)[:, None]) ** 2
        g = 1.0 / (1.0 + q)                                               # 12 dB/oct, schuift mee
        g += wash.astype(np.float32)[:, None] * self.hp_wash              # nawassen: zacht, hoog ruisen
        out = np.zeros_like(pad)
        for c in range(x.shape[1]):
            spec = np.fft.rfft(pad[idx, c] * self.win, axis=1) * g
            y = (np.fft.irfft(spec, F, axis=1) * self.win).astype(np.float32)
            for k in range(F // H):                                       # overlap-add zonder Python-lus per frame
                part = y[k::F // H]
                start = k * H
                out[start:start + part.size, c] += part.reshape(-1)[:len(out) - start]
        return out[F // 2:F // 2 + L]

    @staticmethod
    def _wobble(rng, L: int, sigma_s: float) -> np.ndarray:
        """Vloeiend toevalsverloop (gemiddeld 0, spreiding 1) over L samples: water dat blijft bewegen."""
        rate = 50
        m = int(L / SR * rate) + 8
        k = np.arange(-int(3 * sigma_s * rate), int(3 * sigma_s * rate) + 1)
        ker = np.exp(-0.5 * (k / (sigma_s * rate)) ** 2)
        v = np.convolve(rng.standard_normal(m + len(k)), ker, mode="valid")[:m]
        v = (v - v.mean()) / (v.std() or 1.0)
        return np.interp(np.arange(L) / SR * rate, np.arange(m), v).astype(np.float32)

    def _wave(self, buf, off: int, s_abs: int) -> None:
        r = self.rng
        swell = float(self.swell.at(np.array([s_abs / SR]))[0])
        size = float(np.clip(0.75 + 0.18 * swell + r.normal(0, 0.12), 0.4, 1.15))
        tp = r.uniform(4.5, 7.0) * (0.85 + 0.25 * size)                  # aanrollen: 4–8 s
        fall = r.uniform(4.5, 6.5)
        length = tp + 3.6 * fall + 3.5
        L = int(length * SR)
        tt = np.arange(L, dtype=np.float32) / SR
        tf = (np.arange(L // self.HOP + 1) * self.HOP) / SR
        # een golf rolt in delen om: een hoofdstuwing plus 1–3 kleinere ervoor en erna
        amp = np.zeros(L, np.float32)
        rumble = np.zeros(L, np.float32)
        bright = np.zeros(len(tf), np.float32)
        surges = [(0.0, 1.0, 1.0)] + [(r.uniform(-1.5, 3.5), r.uniform(0.3, 0.6), r.uniform(0.65, 0.9))
                                      for _ in range(int(r.integers(1, 4)))]
        for d, a_, w in surges:
            c = tp + d
            amp += a_ * self._bell(tt, c, tp / 1.6 * w, fall * w, 1.3)
            rumble += a_ * self._bell(tt, c - 0.8, tp / 1.4 * w, fall * 0.9 * w, 1.3)
            bright += a_ * self._bell(tf, c + 0.3, tp / 1.5 * w, fall * 1.1 * w, 1.3)
        amp /= amp.max()
        rumble /= rumble.max()
        bright /= bright.max()
        fc = 650.0 + (1400.0 + 2800.0 * size) * bright ** 1.4        # blijft ook in het dal open: geen 'filter-woesj'
        wash = self._bell(tf, tp + 1.4, tp / 1.3, fall * 1.5, 1.3) * size
        x = _seg(self.water, int(r.integers(0, len(self.water))), L)
        sig = self._filtered(x, fc, wash)
        common = 0.15 * self._wobble(r, L, 0.18) + 0.07 * self._wobble(r, L, 0.05)   # traag golvend spel, vooral gedeeld
        for c in range(2):
            sig[:, c] *= amp * (1.0 + common + 0.03 * self._wobble(r, L, 0.25))
        sig += 0.5 * _seg(self.low, int(r.integers(0, len(self.low))), L) * rumble[:, None]
        p0, dp = r.uniform(-0.5, 0.5), r.uniform(-0.35, 0.35)            # golf loopt langs de kust
        p = p0 + dp * np.clip(tt / length, 0, 1)
        gl, gr = _pan(0.2 * p)                                            # breed stereo, nauwelijks verschuiven
        fade = np.minimum(1.0, (length - tt) / 2.0)
        sig[:, 0] *= gl * fade * size
        sig[:, 1] *= gr * fade * size
        buf[off:off + L] += sig

    def _render(self, buf, s0, n) -> None:
        r = self.rng
        t = (s0 + np.arange(n)) / SR
        sw = self.swell.at(t)
        buf[:n] += _seg(self.low, s0, n) * (0.30 * (0.85 + 0.15 * sw))[:, None].astype(np.float32)   # verre branding
        while self.next_wave < s0 + n:
            self._wave(buf, self.next_wave - s0, self.next_wave)
            self.next_wave += int(r.uniform(7.5, 12.0) * SR)


# ---------------------------------------------------------------- wind

class Wind(_Layer):
    TAIL = 0.1
    CALIBRATE = 150.0

    def _build(self, rng) -> None:
        n = 1 << 21
        self.rumble = _colored(rng, n, lambda f: _hp(f, 20, 2) * _lp(f, 160, 2), corr=0.6)
        self.body = _colored(rng, n, lambda f: np.exp(-(np.log(f / 480) ** 2) / (2 * 0.6 ** 2)), corr=0.4)
        self.air = _colored(rng, n, lambda f: np.exp(-(np.log(f / 2600) ** 2) / (2 * 0.55 ** 2)), corr=0.2)
        self.leaves = _colored(rng, n, lambda f: _hp(f, 3000, 2) * _lp(f, 10000, 2), corr=0.05)
        lpz = lambda f: np.exp(-(f / 7.0) ** 2)                          # smalbandig: ±7 Hz
        self.howl_re = [_colored(rng, n, lpz, channels=1) for _ in range(3)]
        self.howl_im = [_colored(rng, n, lpz, channels=1) for _ in range(3)]
        self.howl_f0 = [rng.uniform(280, 380), rng.uniform(460, 620), rng.uniform(720, 950)]
        self.howl_lvl = [0.09, 0.065, 0.04]
        self.howl_pan = [-0.4, 0.35, 0.05]

    def _start(self) -> None:
        r = self.rng
        self.g_slow, self.g_fast, self.g_pan = _Drift(r, 45.0), _Drift(r, 10.0), _Drift(r, 25.0)
        self.phi = [0.0, 0.0, 0.0]
        self.howl_amp = [_Drift(r, r.uniform(8, 16)) for _ in range(3)]   # elke toon komt op zijn eigen moment op
        self.howl_pitch = [_Drift(r, r.uniform(12, 25)) for _ in range(3)]    # en zwerft wat in toonhoogte

    def _render(self, buf, s0, n) -> None:
        r = self.rng
        t = (s0 + np.arange(n)) / SR
        g = np.clip(0.45 + 0.22 * self.g_slow.at(t) + 0.15 * self.g_fast.at(t), 0.0, 1.0)
        f32 = lambda x: x.astype(np.float32)[:, None]
        sig = _seg(self.rumble, s0, n) * f32(0.22 + 0.45 * g)
        sig += _seg(self.body, s0, n) * f32(0.12 + 0.85 * g ** 1.4)
        sig += _seg(self.air, s0, n) * f32(0.03 + 0.35 * g ** 2.2)
        rustle = _crackle(r, n, 60.0, 1.5)                    # bladeren: zacht ruisen, niet knisperen
        sig += _seg(self.leaves, s0, n) * f32(0.15 * g ** 2.6 * (0.8 + 0.2 * rustle))
        for k in range(3):                                              # 'whoei': zacht huilen, met variatie
            pitch = 1.0 + 0.10 * self.howl_pitch[k].at(t)
            freq = self.howl_f0[k] * (0.8 + 0.45 * g) * pitch
            ph = self.phi[k] + TAU * np.cumsum(freq) / SR
            self.phi[k] = float(ph[-1] % TAU)
            h = _seg(self.howl_re[k], s0, n) * np.cos(ph) - _seg(self.howl_im[k], s0, n) * np.sin(ph)
            presence = np.clip(0.45 + 0.55 * self.howl_amp[k].at(t), 0, 1) ** 1.6
            h *= self.howl_lvl[k] * presence * (0.25 + 0.75 * g ** 1.5)
            gl, gr = _pan(self.howl_pan[k])
            sig[:, 0] += (h * gl).astype(np.float32)
            sig[:, 1] += (h * gr).astype(np.float32)
        gl, gr = _pan(0.3 * self.g_pan.at(t))                           # vlagen trekken langzaam van links naar rechts
        sig[:, 0] *= f32(gl)[:, 0]
        sig[:, 1] *= f32(gr)[:, 0]
        buf[:n] += sig


# ---------------------------------------------------------------- bron voor de mix

KINDS = {"rain": Rain, "ocean": Ocean, "wind": Wind}


class NatureSource:
    """Zelfde aansluiting als de andere bronnen: read(n) -> (n, 2) float32, gemiddeld op `rms`,
    iets voller in de rustige/hoge-energie delen van de sessie (energy(t))."""

    def __init__(self, kind: str, seed: int, energy, rms: float):
        self.layer = KINDS[kind](seed + 7919)
        self.energy, self.rms = energy, rms
        self.pos = 0

    def read(self, n: int) -> np.ndarray:
        x = self.layer.read(n)
        e0, e1 = self.energy(self.pos / SR), self.energy((self.pos + n) / SR)
        self.pos += n
        g = np.linspace(0.8 + 0.35 * e0, 0.8 + 0.35 * e1, n, dtype=np.float32) * (self.rms / 0.93)
        x = x * g[:, None]
        lim = np.float32(self.rms * 8.0)                      # zachte begrenzer: geen scherpe uitschieters
        return (lim * np.tanh(x / lim)).astype(np.float32)
