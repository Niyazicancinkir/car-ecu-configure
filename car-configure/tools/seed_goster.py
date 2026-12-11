"""Çekim için: GEM'den (0x726) yalnızca seed ister.

Gönderilenler: 10 85 (Ford oturumu) -> 27 01 (seed iste) -> 10 81 (normal oturuma dön).
27 02 (anahtar) GÖNDERMEZ, 3B (yazma) GÖNDERMEZ. Yanlış anahtar denemesi olmadığı için
modül kilitlenmez.

Kullanım (car-configure klasöründen, Streamlit'te önce Disconnect):
    python tools/seed_goster.py COM3
"""

from __future__ import annotations

import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.connection import ELM327Transport  # noqa: E402

GEM = 0x726
NRC = {
    0x11: "servis desteklenmiyor",
    0x12: "alt fonksiyon desteklenmiyor",
    0x22: "koşullar uygun değil",
    0x33: "güvenlik erişimi reddedildi",
    0x36: "deneme hakkı doldu",
    0x37: "bekleme süresi dolmadı",
}


def hx(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def send(t: ELM327Transport, payload: bytes, note: str) -> bytes:
    print(f">> {hx(payload):<8} ({note})")
    with contextlib.redirect_stdout(io.StringIO()):  # ATSH/ATCRA satırlarını gizle
        resp = t.request(GEM, payload)
    if not resp:
        print(f"<< {t.last_error or 'yanıt yok'}")
    elif resp[0] == 0x7F and len(resp) >= 3:
        print(f"<< {hx(resp)}   ret: {NRC.get(resp[2], hex(resp[2]))}")
    else:
        print(f"<< {hx(resp)}")
    return resp


def connect(port: str) -> ELM327Transport:
    last: Exception | None = None
    for baud in (38400, 115200):
        t = ELM327Transport(port, baud)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                t.connect()
            return t
        except Exception as exc:  # bir sonraki baud hızını dene
            last = exc
            t.close()
    raise SystemExit(f"Bağlanamadım: {last}")


def main() -> None:
    port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
    print(f"GEM 0x726 · {port}")
    t = connect(port)
    print(f"Hat: {t.protocol_name()}\n")
    try:
        session = send(t, bytes([0x10, 0x85]), "Ford oturumu")
        if session[:1] != b"\x50":
            print("\nOturum açılmadı, seed istenmedi.")
            return
        resp = send(t, bytes([0x27, 0x01]), "seed iste")
        if resp[:2] == b"\x67\x01":
            print(f"\nSeed: {hx(resp[2:])}")
            print("Anahtar gönderilmedi. Yazma yok.")
        send(t, bytes([0x10, 0x81]), "normal oturuma dön")
    finally:
        t.close()


if __name__ == "__main__":
    main()
