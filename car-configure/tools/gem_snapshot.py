"""GEM (726) anlık görüntü + karşılaştırma aracı.

FORScan'de bir ayarı değiştirmeden ÖNCE ve SONRA GEM'in okunabilir veri
bloklarının anlık görüntüsünü alır; iki görüntüyü bit düzeyinde karşılaştırıp
hangi bayt/bit'in değiştiğini gösterir. Böylece bir ayarın GEM'de nerede
durduğu (hangi blok, bayt, bit) kesin olarak çıkarılır. Hiçbir şey YAZMAZ.

Kullanım (car-configure klasöründen):
    # Anlık görüntü al (FORScan'de değişiklikten hemen önce):
    python tools/gem_snapshot.py snap snapshots/once.json

    # FORScan'de ayarı değiştir, araçta kontağı kapatıp aç, sonra:
    python tools/gem_snapshot.py snap snapshots/sonra.json

    # Farkı göster:
    python tools/gem_snapshot.py diff snapshots/once.json snapshots/sonra.json --label "Otomatik kilit AÇIK"

COM portu --port ile değiştirilebilir (varsayılan COM3).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys

# Proje kökünü (car-configure/) yola ekle ki `core` paketini bulabilelim.
_THIS = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_THIS)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.connection import ELM327Transport  # noqa: E402

GEM_ADDR = 0x726

# snap: okunan bloklar. 21 00-FF tamamı + bilinen 22 blokları.
# Tarama (gem_scan) bu araçta yalnızca aşağıdaki blokların yanıt verdiğini
# gösterdi; listeyi sabitlemek anlık görüntüyü ~15 sn'den ~2 sn'ye indirir.
KNOWN_22 = [
    "0200", "0202", "C111", "C134", "C136", "D100", "D102",
    "E111", "E114", "E200", "E217", "E219", "E21A",
]

# Kontak/zaman ile kendiliğinden değişen, ayar OLMAYAN bloklar. diff bunları
# atlar ki gerçek ayar değişiklikleri arasında gürültü olarak görünmesin.
NOISE_BLOCKS = {"22D102", "22C134"}


def _read_block(t: ELM327Transport, payload: bytes) -> list[int] | None:
    """Tek bir okuma isteği gönderir; pozitif yanıtın veri baytlarını döndürür."""
    resp = t.request(GEM_ADDR, payload)
    if not resp or resp[0] == 0x7F:
        return None
    # Pozitif yanıt: ilk bayt servis+0x40, ardından istenen kimlik baytları gelir.
    # 61 <lid> ...  /  62 <hi> <lo> ...  → kimlik baytlarını atlayıp veriyi al.
    skip = 2 if payload[0] == 0x21 else 3
    return list(resp[skip:])


def take_snapshot(port: str) -> dict:
    t = ELM327Transport(port, 38400)
    t.connect()
    proto = t.protocol_name()
    print(f"Protokol: {proto}", flush=True)
    if "MS-CAN" not in proto:
        t.close()
        sys.exit("HATA: GEM MS-CAN üzerinde görünmüyor. Switch'i MS-CAN'a alın.")

    blocks: dict[str, list[int]] = {}
    for lid in range(0x100):
        data = _read_block(t, bytes([0x21, lid]))
        if data is not None:
            blocks[f"21{lid:02X}"] = data
            print(f"  21 {lid:02X}: {_hex(data)}", flush=True)
    for key in KNOWN_22:
        data = _read_block(t, bytes([0x22, int(key[:2], 16), int(key[2:], 16)]))
        if data is not None:
            blocks[f"22{key}"] = data
            print(f"  22 {key}: {_hex(data)}", flush=True)
    volt = t.read_voltage()
    t.close()
    return {
        "taken_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "module": "GEM/BCM 0x726",
        "protocol": proto,
        "voltage": volt,
        "blocks": blocks,
    }


def _hex(data: list[int]) -> str:
    return " ".join(f"{b:02X}" for b in data)


def _bit_diff(old: int, new: int) -> str:
    """İki bayt arasında değişen bitleri '7↓ 2↑' gibi gösterir (↑ = 0→1, ↓ = 1→0)."""
    parts = []
    for bit in range(7, -1, -1):
        o, n = (old >> bit) & 1, (new >> bit) & 1
        if o != n:
            parts.append(f"bit{bit}{'↑' if n else '↓'}")
    return " ".join(parts)


def diff_snapshots(before: dict, after: dict, label: str) -> None:
    b, a = before["blocks"], after["blocks"]
    print(f"\n=== Karşılaştırma: {label or '(etiketsiz)'} ===")
    print(f"ÖNCE : {before.get('taken_at')}  @ {before.get('voltage')}")
    print(f"SONRA: {after.get('taken_at')}  @ {after.get('voltage')}\n")

    changed = 0
    for key in sorted(set(b) | set(a)):
        if key in NOISE_BLOCKS:
            continue
        ob, nb = b.get(key), a.get(key)
        if ob == nb:
            continue
        if ob is None or nb is None:
            print(f"[{key}] blok yalnızca bir görüntüde var (ÖNCE={ob}, SONRA={nb})")
            changed += 1
            continue
        for i in range(max(len(ob), len(nb))):
            ovb = ob[i] if i < len(ob) else None
            nvb = nb[i] if i < len(nb) else None
            if ovb != nvb:
                changed += 1
                bits = _bit_diff(ovb, nvb) if None not in (ovb, nvb) else ""
                print(f"[{key}] bayt {i}: {ovb if ovb is None else f'{ovb:02X}'} "
                      f"→ {nvb if nvb is None else f'{nvb:02X}'}   {bits}")

    if not changed:
        print("Hiçbir bayt değişmedi.")
        print("İpucu: FORScan'de yazma sonrası kontağı kapatıp açtınız mı? "
              "Bazı ayarlar ancak kontak çevriminden sonra bloklara yansır.")
    else:
        print(f"\nToplam {changed} bayt değişti. Yukarıdaki (blok, bayt, bit) = o ayarın adresi.")


def main() -> None:
    p = argparse.ArgumentParser(description="GEM anlık görüntü + bit karşılaştırma")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("snap", help="Anlık görüntü al ve dosyaya kaydet")
    ps.add_argument("out")
    ps.add_argument("--port", default="COM3")

    pd = sub.add_parser("diff", help="İki anlık görüntüyü karşılaştır")
    pd.add_argument("before")
    pd.add_argument("after")
    pd.add_argument("--label", default="")

    args = p.parse_args()
    if args.cmd == "snap":
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        snap = take_snapshot(args.port)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(snap, f, indent=1, ensure_ascii=False)
        print(f"\n{len(snap['blocks'])} blok kaydedildi → {args.out}")
    elif args.cmd == "diff":
        with open(args.before, encoding="utf-8") as f:
            before = json.load(f)
        with open(args.after, encoding="utf-8") as f:
            after = json.load(f)
        diff_snapshots(before, after, args.label)


if __name__ == "__main__":
    main()
