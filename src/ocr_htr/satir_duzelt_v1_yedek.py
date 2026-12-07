"""
src/ocr_htr/satir_duzelt.py

Ham Kraken ALTO XML çıktısını (segment -bl) "elle düzeltilmiş" tarza yaklaştıran
temizleme aracı. Kraken'i ÇALIŞTIRMAZ, sadece var olan XML'i okur ve YENİ bir
XML yazar. Girdi dosyalarına asla dokunmaz; çıktı dosyası zaten varsa hata verir.

Yaptıkları:
  a) Çok küçük kutuları (nokta, tek işaret, gürültü) atar.
  b) Aynı satırın parçalarını (taban çizgisi yüksekliği yakın, aynı sütunda)
     tek satırda birleştirir; yeni satırın kutusu/çokgeni tüm parçaları kaplar.
  c) Sayfayı bloklara ayırır: çift sayfada sağ sayfa 1. blok, sol sayfa 2. blok
     (ayarla değiştirilebilir); üstte belirgin boşlukla ayrılmış başlık varsa
     ayrı blok olur.
  d) Sıralama: bloklar sağdan sola, her blokta satırlar yukarıdan aşağı.
     Tek sayfadaki şiir (yan yana iki mısra) düzeninde aynı hizadaki satırlar
     sağdan sola okunur. ID'ler baştan line_01, line_02, ... diye verilir.
  e) Çıktı ALTO v4, BASELINE "x1 y1 x2 y2 ..." -- align_lines.py ile aynı biçim.
  f) İsteğe bağlı: data/raw/.../<N>.txt satır sayısıyla karşılaştırır ve
     tutmayan sayfayı "kontrol gerekli" diye işaretler. Sayıyı tutturmak için
     hiçbir satır silinmez/eklenmez.

Kullanım (PowerShell, repo kökünden):
  Tek sayfa:
    python src\\ocr_htr\\satir_duzelt.py tek GIRIS.xml GIRIS.png CIKIS_KLASORU --txt BEKLENEN.txt
  Klasör:
    python src\\ocr_htr\\satir_duzelt.py klasor GIRIS_KLASORU CIKIS_KLASORU --txt-klasoru data\\raw\\manual_hw2 --sayfalar 37-50
  Ayar değiştirme (birden çok kez verilebilir):
    --ayar cift_sayfa_sira=sol_once --ayar kucuk_alan_kat=0.3
"""

from __future__ import annotations

import argparse
import copy
import statistics
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

ALTO_NS = "http://www.loc.gov/standards/alto/ns-v4#"
ET.register_namespace("", ALTO_NS)
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
NS = {"a": ALTO_NS}

# ---------------------------------------------------------------------------
# AYARLAR
# Temel aldığım ölçümler (kraken_egitim_2_dogrulanmis, 10 ve 34 hariç, 33 sayfa,
# 926 satır):
#   satır yüksekliği: medyan 44 px, p10 36, p90 51  (sayfa yüksekliğinin ~%5,5'i)
#   satır genişliği:  medyan 311 px; sayfa genişliğine oranı medyan 0,34
#   tek sayfa en/boy oranı 0,48-0,55; çift sayfa 1,10-1,39
#   çift sayfada sol sayfa x = 0,01-0,41 W, sağ sayfa x = 0,59-0,99 W
#   başlık (sayfa 4): üstte 2 satır, gövdeden ~1,6 satır aralığı boşlukla ayrık
#   satır aralığı (merkezden merkeze) ≈ 1,15-1,25 x satır yüksekliği
# Tüm "_kat" değerleri sayfanın kendi medyan parça yüksekliği (h) ya da satır
# aralığı ile çarpılır; böylece farklı çözünürlükteki sayfalarda da çalışır.
# ---------------------------------------------------------------------------
AYARLAR = {
    # sayfa tipi
    "cift_sayfa_oran": 0.90,      # en/boy >= bu ise çift sayfa (iki yaprak yan yana)
    "cilt_ara_min": 0.35,         # cilt boşluğu (iki sayfa arası) aranacak x aralığı, W oranı
    "cilt_ara_max": 0.65,
    "cift_sayfa_sira": "sag_once",  # "sag_once" (sağ sayfa 1. blok) ya da "sol_once"
    # a) gürültü eleme (parça düzeyi): nokta / leke
    #    Not: doğrulanmış örneklerde 13-30 px genişliğinde ama 0,45h'den yüksek
    #    tek başına duran kutular GERÇEK satır olarak tutulmuş (bölüm arası işaret);
    #    bu yüzden sadece hem alçak hem küçük alanlı kutular atılır.
    "kucuk_yukseklik_kat": 0.40,  # yükseklik < 0.40*h  VE
    "kucuk_alan_kat": 0.15,       # alan < 0.15*h*h ise at
    "kucuk_genislik_px": 2,       # genişliği <= 2 px olan çizgi kalıntılarını at
    # a) gürültü eleme (birleştirme sonrası, satır düzeyi)
    "kisa_satir_kat": 0.25,       # genişliği < 0.25 * sütunun medyan satır genişliği olan satır "kısa" sayılır
    "ayni_satir_ortusme": 0.55,   # bir satırın yüksekliğinin >= %55'i aynı sütundaki daha büyük bir
                                  # satırın kutusuyla örtüşüyorsa ikisi aynı satırdır (birleştirilir).
                                  # Doğrulanmış veride iki gerçek satır arasında en yüksek örtüşme 0,46.
    "ara_bosluk_kat": 1.50,       # kısa/ince satırın üst ve alt komşu satırları arası <= 1.5 * satır aralığı ise
                                  # arada ayrı satıra yer yoktur -> en yakın komşuya katılır.
                                  # (doğrulanmış verideki gerçek küçük satırlar ~2 satır aralığı boşlukta duruyor)
    "ara_zayif_genislik_kat": 0.60,  # "arada yer yok" kuralı için: genişliği < 0.6 * medyan olan satır da zayıf sayılır
    "kenar_yakin_kat": 0.50,     # sayfanın en üst/altındaki kısa/ince satır tek komşusuna bu kadar yakınsa katılır
    "ince_satir_kat": 0.60,       # yüksekliği < 0.60 * sütunun medyan satır yüksekliği olan satır "ince" sayılır
    "kisa_ortusme": 0.50,         # kısa/ince satır, aynı sütundaki normal satırların kutularıyla dikeyde
                                  # toplam en az bu oranda örtüşüyorsa en çok örtüştüğü satıra katılır
                                  # (satır arası leke, Kraken'in iki satır arasında bulduğu sahte ince satır)
                                  # şiir düzeninde: mısralar arasında (ortada) duran kısa parça,
                                  # aynı hizada mısra satırı varsa atılır (süs / leke)
    # b) aynı satır parçalarını birleştirme
    "satir_tol_kat": 0.40,        # taban çizgisi farkı < 0.40 * satır aralığı ise aynı satır
    "egim_max": 0.15,             # tahmin edilen satır eğimi bu değerle sınırlanır (dy/dx)
    # şiir (yan yana iki mısra) sütunu tespiti
    "misra_sutun_ara_min": 0.30,  # sütun arası aranacak x aralığı, sayfa (yaprak) genişliği oranı
    "misra_sutun_ara_max": 0.70,
    "misra_sutun_esik": 0.50,     # satırların en az bu oranında aynı x'te boşluk varsa iki sütun
    "misra_sira": "sutun",        # "sutun": her bölümde önce sağ mısra sütunu yukarıdan aşağı, sonra sol
                                  #   (doğrulanmış 2,3,4,5,7,8,9,11,12,35 böyle; sayfa 1 farklı)
                                  # "beyit": aynı hizada sağ mısra, sonra sol mısra
    "bolum_bosluk_kat": 1.50,     # şiirde bölüm sınırı: bantlar arası boşluk > 1.5 * medyan bant aralığı
                                  # ya da ortada tek başına duran satır
    "bolum_ayrac_kat": 0.50,      # şiirde hizada tek başına duran ve mısra medyan genişliğinin
                                  # 0.5 katından dar satır bölüm ayracı sayılır (doğrulanmış 4, 6)
    # c) başlık
    "baslik_max_satir": 1,        # başlık en fazla kaç hiza (bant) olabilir; şiirde bir hiza = 2 mısra
                                  # (2 yapılınca doğrulanmış 2 ve 8'de şiirin ilk bölümü başlık sanıldı)
    "baslik_bosluk_kat": 1.50,    # başlık ile gövde arası > 1.5 * medyan satır aralığı ise başlık ayrı blok
}

SAYISAL_OLMAYAN = {"cift_sayfa_sira", "misra_sira"}


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------

def _f(e, k, d=0.0) -> float:
    try:
        return float(e.get(k, d))
    except (TypeError, ValueError):
        return d


def _nums(s: str | None) -> list[tuple[float, float]]:
    if not s:
        return []
    v = s.replace(",", " ").split()
    out = []
    for i in range(0, len(v) - 1, 2):
        try:
            out.append((float(v[i]), float(v[i + 1])))
        except ValueError:
            continue
    return out


def _median(v, default=0.0):
    v = [x for x in v if x is not None]
    return statistics.median(v) if v else default


def _convex_hull(points):
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _fmt(points) -> str:
    return " ".join(f"{int(round(x))} {int(round(y))}" for x, y in points)


class Parca:
    """Ham XML'deki bir TextLine (satır parçası)."""

    def __init__(self, tl):
        self.el = tl
        self.x0 = _f(tl, "HPOS")
        self.y0 = _f(tl, "VPOS")
        self.w = _f(tl, "WIDTH")
        self.h = _f(tl, "HEIGHT")
        self.bl = sorted(_nums(tl.get("BASELINE")), key=lambda p: p[0])
        poly = tl.find("a:Shape/a:Polygon", NS)
        self.poly = _nums(poly.get("POINTS")) if poly is not None else []
        if not self.poly:
            self.poly = [(self.x0, self.y0), (self.x1, self.y0), (self.x1, self.y1), (self.x0, self.y1)]
        if not self.bl:
            yb = self.y0 + 0.75 * self.h
            self.bl = [(self.x0, yb), (self.x1, yb)]
        self.tagrefs = tl.get("TAGREFS")

    @property
    def x1(self):
        return self.x0 + self.w

    @property
    def y1(self):
        return self.y0 + self.h

    @property
    def cx(self):
        return self.x0 + self.w / 2

    @property
    def by(self):
        """Taban çizgisinin ortalama y'si."""
        return sum(p[1] for p in self.bl) / len(self.bl)

    def egim(self):
        if len(self.bl) < 2:
            return None
        (xa, ya), (xb, yb) = self.bl[0], self.bl[-1]
        if xb - xa < 1:
            return None
        return (yb - ya) / (xb - xa)

    def y_at(self, x, egim):
        """Bu parçanın taban çizgisinin x'teki (gerekirse uzatılmış) y değeri."""
        xs = [p[0] for p in self.bl]
        if xs[0] <= x <= xs[-1]:
            for (xa, ya), (xb, yb) in zip(self.bl, self.bl[1:]):
                if xa <= x <= xb:
                    return ya if xb == xa else ya + (yb - ya) * (x - xa) / (xb - xa)
        ref = self.bl[0] if x < xs[0] else self.bl[-1]
        return ref[1] + egim * (x - ref[0])


class Satir:
    def __init__(self, p: Parca):
        self.parcalar = [p]

    def ekle(self, p):
        self.parcalar.append(p)

    @property
    def x0(self):
        return min(p.x0 for p in self.parcalar)

    @property
    def x1(self):
        return max(p.x1 for p in self.parcalar)

    @property
    def y0(self):
        return min(p.y0 for p in self.parcalar)

    @property
    def y1(self):
        return max(p.y1 for p in self.parcalar)

    @property
    def w(self):
        return self.x1 - self.x0

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2

    @property
    def by(self):
        top = sum(p.w for p in self.parcalar) or 1
        return sum(p.by * p.w for p in self.parcalar) / top

    def y_at(self, x, egim):
        en_yakin = min(self.parcalar, key=lambda p: 0 if p.x0 <= x <= p.x1 else min(abs(x - p.x0), abs(x - p.x1)))
        return en_yakin.y_at(x, egim)

    def baseline(self):
        """Parçaların taban çizgilerini birleştir; üst üste binen bölgede geniş parçayı tercih et."""
        kaplanan = []
        noktalar = []
        for p in sorted(self.parcalar, key=lambda q: -q.w):
            for x, y in p.bl:
                if not any(a <= x <= b for a, b in kaplanan):
                    noktalar.append((x, y))
            kaplanan.append((p.bl[0][0], p.bl[-1][0]))
        noktalar.sort(key=lambda q: q[0])
        # aynı x'teki tekrarları at
        temiz = []
        for pt in noktalar:
            if temiz and abs(pt[0] - temiz[-1][0]) < 1:
                continue
            temiz.append(pt)
        if len(temiz) == 1:
            temiz.append((temiz[0][0] + 1, temiz[0][1]))
        return temiz

    def polygon(self):
        if len(self.parcalar) == 1:
            return self.parcalar[0].poly
        pts = [pt for p in self.parcalar for pt in p.poly]
        return _convex_hull(pts)


# ---------------------------------------------------------------------------
# Adımlar
# ---------------------------------------------------------------------------

def gurultu_ele(parcalar, A):
    h = _median([p.h for p in parcalar], 1.0)
    kalan, atilan = [], []
    for p in parcalar:
        if ((p.h < A["kucuk_yukseklik_kat"] * h and p.w * p.h < A["kucuk_alan_kat"] * h * h)
                or p.w <= A["kucuk_genislik_px"]):
            atilan.append(p)
        else:
            kalan.append(p)
    return kalan, atilan, h


def egim_tahmini(parcalar, A, h):
    egimler = [p.egim() for p in parcalar if p.w > 3 * h]
    e = _median([x for x in egimler if x is not None], 0.0)
    return max(-A["egim_max"], min(A["egim_max"], e))


def satir_araligi(parcalar, h):
    """Büyük parçaların taban çizgisi y farklarından tipik satır aralığı."""
    ys = sorted(p.by for p in parcalar if p.w > 2 * h)
    farklar = [b - a for a, b in zip(ys, ys[1:]) if b - a > 0.5 * h]
    return _median(farklar, 1.2 * h)


def satirlara_birlestir(parcalar, egim, aralik, A):
    satirlar: list[Satir] = []
    tol = A["satir_tol_kat"] * aralik
    for p in sorted(parcalar, key=lambda q: -q.w):
        en_iyi, en_iyi_fark = None, None
        for s in satirlar:
            fark = abs(p.by - s.y_at(p.cx, egim))
            if fark <= tol and (en_iyi_fark is None or fark < en_iyi_fark):
                en_iyi, en_iyi_fark = s, fark
        if en_iyi is None:
            satirlar.append(Satir(p))
        else:
            en_iyi.ekle(p)
    return satirlar


def cilt_boslugu(parcalar, W, A):
    """Çift sayfada iki yaprak arasındaki boşluğun x'i (en az kaplanan dikey şerit)."""
    a, b = int(A["cilt_ara_min"] * W), int(A["cilt_ara_max"] * W)
    en_iyi_x, en_iyi_kap = W / 2, None
    for x in range(a, b + 1, 2):
        kap = sum(p.h for p in parcalar if p.x0 <= x <= p.x1)
        if en_iyi_kap is None or kap < en_iyi_kap or (kap == en_iyi_kap and abs(x - W / 2) < abs(en_iyi_x - W / 2)):
            en_iyi_x, en_iyi_kap = x, kap
    return en_iyi_x


def misra_sutun_ayir(parcalar, egim, aralik, A):
    """Yaprakta yan yana iki sütun (mısra) var mı? Varsa ayırma x'ini döndür."""
    if len(parcalar) < 6:
        return None
    x0 = min(p.x0 for p in parcalar)
    x1 = max(p.x1 for p in parcalar)
    gen = x1 - x0
    if gen <= 0:
        return None
    on_satirlar = satirlara_birlestir(parcalar, egim, aralik, A)
    if len(on_satirlar) < 4:
        return None
    en_iyi_x, en_iyi_skor = None, 0.0
    for x in range(int(x0 + A["misra_sutun_ara_min"] * gen), int(x0 + A["misra_sutun_ara_max"] * gen) + 1, 2):
        say = 0
        for s in on_satirlar:
            sol = any(p.x1 < x for p in s.parcalar)
            sag = any(p.x0 > x for p in s.parcalar)
            kapali = any(p.x0 <= x <= p.x1 for p in s.parcalar)
            if sol and sag and not kapali:
                say += 1
        skor = say / len(on_satirlar)
        if skor > en_iyi_skor:
            en_iyi_x, en_iyi_skor = x, skor
    if en_iyi_skor >= A["misra_sutun_esik"]:
        return en_iyi_x
    return None


def _dikey_ortusme(a, b):
    """a'nın yüksekliğinin ne kadarı b'nin dikey aralığıyla örtüşüyor (0-1)."""
    ov = min(a.y1, b.y1) - max(a.y0, b.y0)
    return max(0.0, ov) / max(1.0, a.y1 - a.y0)


def kisa_satirlari_kat(satirlar, A, aralik):
    """Kısa ya da alçak (ince) satır, aynı sütundaki normal satırların kutularıyla dikeyde
    toplamda yeterince örtüşüyorsa (satır arası leke, harf uzantısı, Kraken'in iki satır
    arasında bulduğu sahte ince satır) en çok örtüştüğü satıra katılır.
    Döndürür: (kalan, katilan_sayisi)."""
    def zayif(s, gen_kat=None):
        gk = A["kisa_satir_kat"] if gen_kat is None else gen_kat
        return s.w < gk * med_w or (s.y1 - s.y0) < A["ince_satir_kat"] * med_h

    # 1) aynı sütunda daha büyük bir satırın kutusuyla dikeyde çok örtüşen satır onun parçasıdır
    satirlar = list(satirlar)
    katilan = 0
    degisti = True
    while degisti:
        degisti = False
        satirlar.sort(key=lambda s: s.w * (s.y1 - s.y0))
        for i, k in enumerate(satirlar):
            buyukler = satirlar[i + 1:]
            aday = max(buyukler, key=lambda u: _dikey_ortusme(k, u), default=None)
            if aday is not None and _dikey_ortusme(k, aday) >= A["ayni_satir_ortusme"]:
                for p in k.parcalar:
                    aday.ekle(p)
                satirlar.pop(i)
                katilan += 1
                degisti = True
                break

    # medyanlar birleştirmeden SONRA hesaplanır (parçalı liste medyanı küçültür)
    med_w = _median([s.w for s in satirlar], 0.0)
    med_h = _median([s.y1 - s.y0 for s in satirlar], 0.0)

    # 2) kısa/ince satır, komşu satırlarla toplamda yeterince örtüşüyorsa en çok örtüştüğüne katılır
    # 3) (aşağıda) üst-alt komşusu normal aralıktaysa en yakın komşuya katılır;
    #    bu adım için zayıflık genişlik eşiği ara_zayif_genislik_kat'tır.
    uzun = [s for s in satirlar if not zayif(s, A["ara_zayif_genislik_kat"])]
    kisa = [s for s in satirlar if zayif(s, A["ara_zayif_genislik_kat"])]
    kalan = list(uzun)
    for k in kisa:
        aday = max(uzun, key=lambda u: _dikey_ortusme(k, u), default=None)
        toplam = sum(_dikey_ortusme(k, u) for u in uzun)
        if aday is None:
            kalan.append(k)
            continue
        # örtüşme kuralı (2) sadece gerçekten kısa/ince satırlara uygulanır
        if toplam < A["kisa_ortusme"] or not zayif(k):
            # 3) üst ve alt komşu normal satır aralığındaysa arada ayrı bir satıra yer yok
            ust = [u for u in uzun if u.by < k.by]
            alt = [u for u in uzun if u.by >= k.by]
            u1 = max(ust, key=lambda u: u.by, default=None)
            u2 = min(alt, key=lambda u: u.by, default=None)
            aday = None
            if u1 is not None and u2 is not None:
                if u2.by - u1.by <= A["ara_bosluk_kat"] * aralik:
                    aday = u1 if k.by - u1.by <= u2.by - k.by else u2
            else:
                tek = u1 or u2
                if tek is not None and abs(k.by - tek.by) <= A["kenar_yakin_kat"] * aralik:
                    aday = tek
        if aday is not None:
            for p in k.parcalar:
                aday.ekle(p)
            katilan += 1
        else:
            kalan.append(k)
    return kalan, katilan


def _bantla(satirlar, tol):
    satirlar = sorted(satirlar, key=lambda s: s.by)
    bantlar: list[list[Satir]] = []
    for s in satirlar:
        if bantlar and abs(s.by - _median([q.by for q in bantlar[-1]])) <= tol:
            bantlar[-1].append(s)
        else:
            bantlar.append([s])
    return bantlar


def yaprak_isle(parcalar, A, h_sayfa):
    """Bir yaprak (tek sayfa ya da çift sayfanın bir yarısı) -> (başlık satırları, gövde satırları, bilgi)."""
    bilgi = {"misra_sutun": False, "kisa_katilan": 0, "orta_atilan": 0}
    if not parcalar:
        return [], [], bilgi
    egim = egim_tahmini(parcalar, A, h_sayfa)
    aralik = satir_araligi(parcalar, h_sayfa)
    tol = A["satir_tol_kat"] * aralik
    ayir = misra_sutun_ayir(parcalar, egim, aralik, A)

    if ayir is None:
        satirlar = satirlara_birlestir(parcalar, egim, aralik, A)
        satirlar, n = kisa_satirlari_kat(satirlar, A, aralik)
        bilgi["kisa_katilan"] += n
        for s in satirlar:
            s.sutun = "tek"
    else:
        bilgi["misra_sutun"] = True
        bilgi["misra_ayirma_x"] = ayir
        sag = [p for p in parcalar if p.x0 > ayir]
        sol = [p for p in parcalar if p.x1 < ayir]
        orta = [p for p in parcalar if p.x0 <= ayir <= p.x1]
        satirlar = []
        for ad, grup in (("sag", sag), ("sol", sol), ("orta", orta)):
            if not grup:
                continue
            ss = satirlara_birlestir(grup, egim, aralik, A)
            if ad != "orta":
                ss, n = kisa_satirlari_kat(ss, A, aralik)
                bilgi["kisa_katilan"] += n
            for s in ss:
                s.sutun = ad
            satirlar += ss
        # ortadaki kısa parça, aynı hizada mısra satırı varsa süs/leke sayılır -> at
        misralar = [s for s in satirlar if s.sutun in ("sag", "sol")]
        med_m = _median([s.w for s in misralar], 0.0)
        kalan = []
        for s in satirlar:
            if (s.sutun == "orta" and s.w < A["kisa_satir_kat"] * 2 * med_m
                    and any(abs(s.by - m.by) <= tol for m in misralar)):
                bilgi["orta_atilan"] += 1
                continue
            kalan.append(s)
        satirlar = kalan

    # sıralama: yukarıdan aşağı; aynı hizadakiler sağdan sola
    bantlar = _bantla(satirlar, tol)
    for b in bantlar:
        b.sort(key=lambda s: -s.cx)

    ys = [_median([s.by for s in b]) for b in bantlar]
    farklar = [b - a for a, b in zip(ys, ys[1:])]
    med_fark = _median(farklar, aralik)

    # başlık: ilk en fazla N bant (hiza), ardından belirgin boşluk
    baslik_bant = 0
    if len(bantlar) > A["baslik_max_satir"] + 2:
        for k in range(1, int(A["baslik_max_satir"]) + 1):
            if farklar[k - 1] > A["baslik_bosluk_kat"] * med_fark:
                baslik_bant = k
                break
    baslik = [s for b in bantlar[:baslik_bant] for s in b]
    govde_bant = bantlar[baslik_bant:]
    govde_fark = farklar[baslik_bant:]

    if ayir is not None and A["misra_sira"] == "sutun":
        med_misra = _median([s.w for s in satirlar if s.sutun in ("sag", "sol")], 0.0)
        baslik = _bolum_sutun_sirala(baslik)
        # bölüm: ortadaki satırlar ya da büyük dikey boşluklarla ayrılan bant grupları.
        # Her bölümde önce sağ mısra sütunu (yukarıdan aşağı), sonra sol mısra sütunu.
        govde, bolum = [], []
        bilgi["bolum"] = 1 if govde_bant else 0
        for i, b in enumerate(govde_bant):
            if i > 0 and govde_fark[i - 1] > A["bolum_bosluk_kat"] * med_fark and bolum:
                govde += _bolum_sutun_sirala(bolum)
                bolum = []
                bilgi["bolum"] += 1
            # ayraç bant: sadece ortadaki satırlardan oluşan hiza ya da hizada tek başına duran
            # kısa satır (mısra genişliğinin bolum_ayrac_kat katından dar)
            if (all(s.sutun == "orta" for s in b)
                    or (len(b) == 1 and b[0].w < A["bolum_ayrac_kat"] * med_misra)):
                if bolum:
                    govde += _bolum_sutun_sirala(bolum)
                    bolum = []
                    bilgi["bolum"] += 1
                govde += b
            else:
                bolum += b
        govde += _bolum_sutun_sirala(bolum)
    else:
        govde = [s for b in govde_bant for s in b]
    bilgi["egim"] = round(egim, 4)
    bilgi["aralik"] = round(aralik, 1)
    return baslik, govde, bilgi


def _bolum_sutun_sirala(bantlar_listesi):
    sag = [s for s in bantlar_listesi if getattr(s, "sutun", "") == "sag"]
    sol = [s for s in bantlar_listesi if getattr(s, "sutun", "") != "sag"]
    return sag + sol


# ---------------------------------------------------------------------------
# XML yazma
# ---------------------------------------------------------------------------

def _q(tag):
    return f"{{{ALTO_NS}}}{tag}"


def blok_olustur(parent, ad, satirlar, sayac):
    tb = ET.SubElement(parent, _q("TextBlock"))
    x0 = min(s.x0 for s in satirlar)
    y0 = min(s.y0 for s in satirlar)
    x1 = max(s.x1 for s in satirlar)
    y1 = max(s.y1 for s in satirlar)
    tb.set("ID", ad)
    tb.set("TAGS", ad)
    tb.set("HPOS", str(int(x0)))
    tb.set("VPOS", str(int(y0)))
    tb.set("WIDTH", str(int(x1 - x0)))
    tb.set("HEIGHT", str(int(y1 - y0)))
    tb.set("TAGREFS", "TYPE_2")
    sh = ET.SubElement(tb, _q("Shape"))
    ET.SubElement(sh, _q("Polygon")).set("POINTS", _fmt([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))
    for s in satirlar:
        sayac[0] += 1
        tl = ET.SubElement(tb, _q("TextLine"))
        tl.set("ID", f"line_{sayac[0]:02d}")
        tl.set("HPOS", str(int(s.x0)))
        tl.set("VPOS", str(int(s.y0)))
        tl.set("WIDTH", str(int(s.w)))
        tl.set("HEIGHT", str(int(s.y1 - s.y0)))
        tl.set("BASELINE", _fmt(s.baseline()))
        tl.set("TAGREFS", s.parcalar[0].tagrefs or "TYPE_1")
        sh = ET.SubElement(tl, _q("Shape"))
        ET.SubElement(sh, _q("Polygon")).set("POINTS", _fmt(s.polygon()))
        ET.SubElement(tl, _q("String")).set("CONTENT", "")
    return tb


def sayfa_duzelt(xml_yolu: Path, png_yolu: Path | None, A: dict):
    tree = ET.parse(xml_yolu)
    root = tree.getroot()
    page = root.find(".//a:Page", NS)
    W, H = _f(page, "WIDTH"), _f(page, "HEIGHT")
    if png_yolu is not None:
        from PIL import Image
        with Image.open(png_yolu) as im:
            if im.size != (int(W), int(H)):
                raise ValueError(f"Resim boyutu {im.size} XML'deki sayfa boyutu {(int(W), int(H))} ile uyuşmuyor")

    ham = [t for t in root.findall(".//a:TextLine", NS) if t.get("DISABLED") != "true"]
    parcalar = [Parca(t) for t in ham]
    parcalar, atilan, h = gurultu_ele(parcalar, A)

    cift = (W / H) >= A["cift_sayfa_oran"] if H else False
    bloklar = []  # (ad, satirlar)
    bilgi = {"ham": len(ham), "kucuk_atilan": len(atilan), "cift_sayfa": cift, "h_medyan": round(h, 1)}
    if cift:
        gx = cilt_boslugu(parcalar, W, A)
        bilgi["cilt_x"] = gx
        sag = [p for p in parcalar if p.cx >= gx]
        sol = [p for p in parcalar if p.cx < gx]
        yapraklar = [("sag", sag), ("sol", sol)]
        if A["cift_sayfa_sira"] == "sol_once":
            yapraklar.reverse()
        for ad, pp in yapraklar:
            bas, gov, yb = yaprak_isle(pp, A, h)
            bilgi[f"{ad}_yaprak"] = yb
            if bas:
                bloklar.append((f"{ad}_baslik", bas))
            if gov:
                bloklar.append((f"{ad}_sayfa", gov))
    else:
        bas, gov, yb = yaprak_isle(parcalar, A, h)
        bilgi["yaprak"] = yb
        if bas:
            bloklar.append(("baslik", bas))
        if gov:
            bloklar.append(("govde", gov))

    # eski blokları kaldır, yenilerini PrintSpace'e yaz
    ps = root.find(".//a:PrintSpace", NS)
    if ps is None:
        ps = page
    parent_map = {c: p for p in root.iter() for c in p}
    for tb in root.findall(".//a:TextBlock", NS):
        parent_map[tb].remove(tb)
    sayac = [0]
    for ad, ss in bloklar:
        blok_olustur(ps, ad, ss, sayac)

    bilgi["yeni"] = sayac[0]
    bilgi["blok"] = len(bloklar)
    bilgi["blok_adlari"] = [ad for ad, _ in bloklar]
    return tree, bilgi


def beklenen_satir(txt_yolu: Path | None):
    if txt_yolu is None or not txt_yolu.exists():
        return None
    with open(txt_yolu, encoding="utf-8") as f:
        return len([l for l in f if l.strip()])


def yaz(tree, cikis: Path):
    if cikis.exists():
        raise FileExistsError(f"Çıktı dosyası zaten var, üzerine yazılmadı: {cikis}")
    ET.indent(tree, space="    ")
    with open(cikis, "xb") as f:  # "x": dosya varsa hata
        tree.write(f, encoding="UTF-8", xml_declaration=True)


def isle_tek(xml_yolu: Path, png_yolu: Path | None, cikis_klasoru: Path, txt_yolu: Path | None, A: dict):
    if xml_yolu.resolve().parent == cikis_klasoru.resolve():
        raise ValueError("Çıktı klasörü girdi klasörüyle aynı olamaz.")
    cikis = cikis_klasoru / xml_yolu.name
    if cikis.exists():
        raise FileExistsError(f"Çıktı dosyası zaten var, üzerine yazılmadı: {cikis}")
    tree, bilgi = sayfa_duzelt(xml_yolu, png_yolu, A)
    bek = beklenen_satir(txt_yolu)
    bilgi["beklenen"] = bek
    if bek is None:
        bilgi["durum"] = "doğrulanamadı (txt yok)"
    else:
        bilgi["durum"] = "tuttu" if bek == bilgi["yeni"] else "kontrol gerekli"
    cikis_klasoru.mkdir(parents=True, exist_ok=True)
    yaz(tree, cikis)
    return bilgi


def _sayfa_listesi(ifade: str | None):
    if not ifade:
        return None
    out = set()
    for parca in ifade.split(","):
        if "-" in parca:
            a, b = parca.split("-")
            out.update(str(i) for i in range(int(a), int(b) + 1))
        else:
            out.add(parca.strip())
    return out


def _ayarlari_oku(liste):
    A = copy.deepcopy(AYARLAR)
    for s in liste or []:
        if "=" not in s:
            raise SystemExit(f"HATA: --ayar ANAHTAR=DEGER biçiminde olmalı: {s}")
        k, v = s.split("=", 1)
        if k not in A:
            raise SystemExit(f"HATA: bilinmeyen ayar '{k}'. Geçerli ayarlar: {', '.join(A)}")
        A[k] = v if k in SAYISAL_OLMAYAN else float(v)
    if A["cift_sayfa_sira"] not in ("sag_once", "sol_once"):
        raise SystemExit("HATA: cift_sayfa_sira 'sag_once' ya da 'sol_once' olmalı")
    if A["misra_sira"] not in ("beyit", "sutun"):
        raise SystemExit("HATA: misra_sira 'beyit' ya da 'sutun' olmalı")
    return A


def _satir_yaz(ad, b):
    print(f"{ad}\tham={b['ham']}\tyeni={b['yeni']}\tbeklenen={b['beklenen']}\tdurum={b['durum']}\t"
          f"blok={b['blok']} {b['blok_adlari']}\tkucuk_atilan={b['kucuk_atilan']}\tcift={b['cift_sayfa']}\t"
          + "\t".join(f"{k}={v}" for k, v in b.items() if k.endswith("yaprak")))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Ham Kraken ALTO XML'ini temizler (yeni dosyaya yazar).")
    alt = ap.add_subparsers(dest="mod", required=True)
    t = alt.add_parser("tek", help="tek sayfa")
    t.add_argument("xml", type=Path)
    t.add_argument("png", type=Path)
    t.add_argument("cikis_klasoru", type=Path)
    t.add_argument("--txt", type=Path, default=None, help="beklenen satır sayısı için .txt")
    k = alt.add_parser("klasor", help="klasördeki tüm XML'ler")
    k.add_argument("giris_klasoru", type=Path)
    k.add_argument("cikis_klasoru", type=Path)
    k.add_argument("--txt-klasoru", type=Path, default=None)
    k.add_argument("--sayfalar", default=None, help="örn. 37-50 ya da 37,39,41-45")
    for p in (t, k):
        p.add_argument("--ayar", action="append", default=[], help="ANAHTAR=DEGER (tekrarlanabilir)")
    args = ap.parse_args(argv)
    A = _ayarlari_oku(args.ayar)
    print("AYARLAR: " + ", ".join(f"{k}={v}" for k, v in A.items()))

    if args.mod == "tek":
        b = isle_tek(args.xml, args.png, args.cikis_klasoru, args.txt, A)
        _satir_yaz(args.xml.stem, b)
        return 0

    secili = _sayfa_listesi(args.sayfalar)
    xmller = sorted((x for x in args.giris_klasoru.glob("*.xml") if secili is None or x.stem in secili),
                    key=lambda x: (len(x.stem), x.stem))
    if not xmller:
        print("HATA: işlenecek XML bulunamadı.")
        return 1
    # önce: hiçbir çıktı dosyası var olmamalı (yarım iş bırakmamak için)
    var = [args.cikis_klasoru / x.name for x in xmller if (args.cikis_klasoru / x.name).exists()]
    if var:
        print("HATA: şu çıktı dosyaları zaten var, hiçbir şey yazılmadı:")
        for v in var:
            print("  ", v)
        return 1
    hata = 0
    for x in xmller:
        png = x.with_suffix(".png")
        txt = (args.txt_klasoru / (x.stem + ".txt")) if args.txt_klasoru else None
        try:
            b = isle_tek(x, png if png.exists() else None, args.cikis_klasoru, txt, A)
            _satir_yaz(x.stem, b)
        except Exception as e:  # tek sayfa hatası diğerlerini durdurmasın
            hata += 1
            print(f"{x.stem}\tHATA: {e}")
    return 1 if hata else 0


if __name__ == "__main__":
    sys.exit(main())
