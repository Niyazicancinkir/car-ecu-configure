"""Araç Gizli Özellik Stüdyosu — Ana Streamlit uygulaması.

Çalıştırma: streamlit run app.py
Simülasyon modu sayesinde araç bağlı olmadan tüm akış uçtan uca test edilebilir.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from core import config_manager as cm
from core import connection
from core.simulator import VirtualECU
from core.uds_protocol import MODULE_ADDR, MODULE_LABEL, UDSClient, UDSError

st.set_page_config(
    page_title="Araç Gizli Özellik Stüdyosu",
    page_icon=":material/directions_car:",
    layout="wide",
)

DTC_MODULES = ["BCM", "IPC", "PCM"]  # Arıza taramasında dolaşılacak modüller


# ---------------------------------------------------------------------------
# Oturum durumu
# ---------------------------------------------------------------------------
def init_state() -> None:
    defaults = {
        "connected": False,
        "transport": None,
        "uds": None,
        "conn_info": {},
        "catalog": cm.load_catalog(),
        "cfg": None,              # {modül: {DID: [bayt listesi]}}
        "backup_path": None,
        "backup_cfg": None,
        "logs": [],
        "dtcs": None,             # son tarama sonucu (liste) / None = hiç taranmadı
        "dtc_scan_time": None,
        "dtc_recurring": [],      # silme sonrası geri gelen kodlar
        "pending_toggle_sync": False,
        "flash": None,            # (tip, mesaj) tek seferlik bildirim
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def log(msg: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    st.session_state.logs.append(f"[{stamp}] {msg}")
    # Günlük sınırsız büyümesin
    if len(st.session_state.logs) > 400:
        st.session_state.logs = st.session_state.logs[-400:]


def flash(kind: str, msg: str) -> None:
    st.session_state.flash = (kind, msg)


def show_flash() -> None:
    item = st.session_state.flash
    if not item:
        return
    kind, msg = item
    {"success": st.success, "warning": st.warning, "error": st.error, "info": st.info}[
        kind
    ](msg)
    st.session_state.flash = None


init_state()
CATALOG = st.session_state.catalog
FEATURES = CATALOG["features"]

# Toggle durumlarını görünüm (sekme) değişimlerinde koru: Streamlit, bir çalıştırmada
# render edilmeyen widget'ların state'ini siler. Yeniden atama, state'i kalıcı yapar.
for _feat in FEATURES:
    _key = f"feat_{_feat['id']}"
    if _key in st.session_state:
        st.session_state[_key] = st.session_state[_key]

# Okuma/yazma/geri yükleme sonrasında toggle'ları gerçek araç durumuyla eşitle.
# (Widget'lar oluşturulmadan ÖNCE, script'in en başında yapılmalıdır.)
if st.session_state.pending_toggle_sync and st.session_state.cfg:
    for _feat in FEATURES:
        st.session_state[f"feat_{_feat['id']}"] = cm.feature_enabled(
            st.session_state.cfg, _feat
        )
    st.session_state.pending_toggle_sync = False


# ---------------------------------------------------------------------------
# Yardımcı akışlar
# ---------------------------------------------------------------------------
def read_full_config(uds: UDSClient) -> dict:
    """Katalogdaki tüm DID'leri araçtan okur ve konfig sözlüğü döndürür."""
    cfg: dict = {}
    for module, did_hex in cm.unique_dids(CATALOG):
        data = uds.read_did(module, int(did_hex, 16))
        cfg.setdefault(module, {})[did_hex] = list(data)
        log(f"   {module} DID {did_hex} okundu: {cm.hex_bytes(list(data))}")
    return cfg


def do_connect(mode: str, port: str | None, baud: str) -> None:
    """Seçilen moda göre bağlantı kurar, konfigi okur ve ilk yedeği alır."""
    with st.status("Bağlantı kuruluyor...", expanded=True) as status:
        try:
            if mode == "sim":
                st.write("🧪 Sanal ECU simülatörü başlatılıyor...")
                transport = VirtualECU(CATALOG, logger=log)
            else:
                if not port:
                    status.update(label="Port seçilmedi!", state="error")
                    st.error("Lütfen bir COM portu seçin.")
                    return
                st.write(f"🔌 {port} portu üzerinden ELM327 başlatılıyor...")
                baud_candidates = (
                    [int(baud)] if baud != "Otomatik" else [38400, 115200]
                )
                transport = None
                last_err: Exception | None = None
                for b in baud_candidates:
                    try:
                        candidate = connection.ELM327Transport(port, b, logger=log)
                        candidate.connect()
                        transport = candidate
                        log(f"ELM327 hazır — {port} @ {b} baud")
                        break
                    except Exception as exc:  # diğer baudrate denenecek
                        last_err = exc
                if transport is None:
                    raise connection.ConnectionError_(
                        f"ELM327 başlatılamadı: {last_err}"
                    )

            transport.connect() if mode == "sim" else None
            uds = UDSClient(transport, logger=log)

            st.write("⚡ Protokol ve akü voltajı okunuyor (ATRV)...")
            voltage = transport.read_voltage()
            protocol = transport.protocol_name()
            log(f"Protokol: {protocol} | Akü: {voltage}")

            st.write("📖 Modül konfigürasyonları okunuyor (22 xx xx)...")
            cfg = read_full_config(uds)

            st.write("💾 Orijinal konfigürasyon yedekleniyor...")
            backup_path = cm.save_backup(cfg)
            log(f"Yedek alındı: {backup_path.name}")

            st.session_state.update(
                transport=transport,
                uds=uds,
                cfg=cfg,
                connected=True,
                backup_path=backup_path,
                backup_cfg=cfg,
                conn_info={
                    "mode": mode,
                    "port": port,
                    "protocol": protocol,
                    "voltage": voltage,
                    "modules": [MODULE_LABEL[m] for m, _ in cm.unique_dids(CATALOG)],
                },
                pending_toggle_sync=True,
                dtcs=None,
                dtc_recurring=[],
            )
            status.update(label="Bağlantı kuruldu ✅", state="complete")
            flash("success", "Araca bağlanıldı, konfigürasyon okundu ve orijinal yedek alındı.")
            st.rerun()
        except (UDSError, connection.ConnectionError_, Exception) as exc:
            status.update(label="Bağlantı başarısız ❌", state="error")
            log(f"HATA: {exc}")
            st.error(f"Bağlantı kurulamadı: {exc}")


def do_disconnect() -> None:
    if st.session_state.transport is not None:
        try:
            st.session_state.transport.close()
        except Exception:
            pass
    st.session_state.update(
        connected=False,
        transport=None,
        uds=None,
        cfg=None,
        conn_info={},
        dtcs=None,
        dtc_recurring=[],
    )
    log("Bağlantı kapatıldı.")


def write_changes(changes: list[dict]) -> bool:
    """Onaylanan değişiklikleri araca yazar ve geri okuyarak doğrular."""
    uds: UDSClient = st.session_state.uds
    new_cfg = cm.apply_changes_to_cfg(st.session_state.cfg, changes)
    dids = sorted({(ch["module"], ch["did"]) for ch in changes})
    try:
        for module, did_hex in dids:
            did = int(did_hex, 16)
            data = bytes(new_cfg[module][did_hex])

            st.write(f"🔐 {module} için güvenlik erişimi (27 01/02)...")
            uds.security_access(module)

            st.write(f"✍️ {module} DID {did_hex} yazılıyor (2E {did_hex} ...)...")
            uds.write_did(module, did, data)

            st.write(f"🔎 Doğrulama için geri okunuyor (22 {did_hex})...")
            verify = uds.read_did(module, did)
            if list(verify) != list(data):
                raise UDSError(
                    f"{module} DID {did_hex} doğrulaması başarısız! "
                    f"Beklenen {cm.hex_bytes(list(data))}, okunan {cm.hex_bytes(list(verify))}"
                )
            log(f"   Doğrulama OK — {module} {did_hex} = {cm.hex_bytes(list(verify))}")
        st.session_state.cfg = new_cfg
        st.session_state.pending_toggle_sync = True
        return True
    except (UDSError, connection.ConnectionError_) as exc:
        log(f"HATA: {exc}")
        st.error(f"Yazma işlemi başarısız: {exc}")
        return False


def scan_dtcs_now() -> list[dict]:
    """Tüm modülleri tarar ve sonuç listesini oturum durumuna kaydeder."""
    uds: UDSClient = st.session_state.uds
    found: list[dict] = []
    for module in DTC_MODULES:
        st.write(f"📡 {MODULE_LABEL[module]} taranıyor (19 02 AF)...")
        try:
            found.extend(uds.read_dtcs(module))
        except (UDSError, connection.ConnectionError_) as exc:
            log(f"   {module} taraması atlandı: {exc}")
    st.session_state.dtcs = found
    st.session_state.dtc_scan_time = datetime.now().strftime("%H:%M:%S")
    return found


def enabled_feature_for_dtc(code: str) -> dict | None:
    """DTC koduna karşılık gelen ve şu an AÇIK olan gizli özelliği bulur."""
    if not st.session_state.cfg:
        return None
    for feat in FEATURES:
        if feat.get("dtc_on_missing_hw") == code and cm.feature_enabled(
            st.session_state.cfg, feat
        ):
            return feat
    return None


# ---------------------------------------------------------------------------
# Onay diyalogları
# ---------------------------------------------------------------------------
@st.dialog("⚠️ Değişiklik Özeti ve Onay", width="large")
def confirm_write_dialog(changes: list[dict]) -> None:
    st.markdown(
        "Bak, şu ayarları değiştirdin. **Araca yazmayı onaylıyor musun?** "
        "Onay verirsen değişiklikler `2E (WriteDataByIdentifier)` komutuyla modüle yazılacak "
        "ve ardından `22` ile geri okunarak doğrulanacak."
    )
    df = pd.DataFrame(
        [
            {
                "Özellik": ch["name"],
                "Modül": ch["module"],
                "Eski Durum": ch["old_state"],
                "Yeni Durum": ch["new_state"],
                "Hex/Byte Değişimi": f"{ch['did']}[{ch['byte_index']}]: {ch['hex_change']}",
            }
            for ch in changes
        ]
    )
    st.dataframe(df, hide_index=True, width="stretch")

    hw_warnings = [ch for ch in changes if ch["enabled"] and ch["hardware_requirement"]]
    for ch in hw_warnings:
        st.warning(
            f"**{ch['name']}** → {ch['hardware_requirement']} "
            f"(Olası arıza kodu: `{ch['dtc_on_missing_hw']}`)",
            icon="⚠️",
        )

    col_yes, col_no = st.columns(2)
    if col_yes.button(
        "✅ Evet, Onaylıyorum ve Araca Yaz", type="primary", width="stretch"
    ):
        with st.status("Değişiklikler araca yazılıyor...", expanded=True) as status:
            ok = write_changes(changes)
            if ok:
                status.update(label="Yazma ve doğrulama tamamlandı ✅", state="complete")
        if ok:
            if hw_warnings:
                names = ", ".join(ch["name"] for ch in hw_warnings)
                flash(
                    "warning",
                    f"Değişiklikler yazıldı ve doğrulandı. Ancak **{names}** donanım "
                    "bağımlıdır — araçta donanım yoksa modül arıza kodu üretebilir. "
                    "**Arıza Kodları (DTC)** sekmesinden tarama yapmanız önerilir.",
                )
            else:
                flash("success", "Tüm değişiklikler araca yazıldı ve geri okunarak doğrulandı. ✅")
            st.rerun()
    if col_no.button("✖️ Vazgeç", width="stretch"):
        st.rerun()


@st.dialog("♻️ Fabrika Ayarlarına Geri Dön")
def confirm_restore_dialog() -> None:
    backup_path = st.session_state.backup_path
    st.markdown(
        f"İlk bağlantıda alınan **orijinal yedek** (`{backup_path.name}`) araca geri "
        "yazılacak. Sonradan açtığınız tüm gizli özellikler fabrika durumuna dönecek."
    )
    col_yes, col_no = st.columns(2)
    if col_yes.button("✅ Evet, Geri Yükle", type="primary", width="stretch"):
        desired = {
            feat["id"]: cm.feature_enabled(st.session_state.backup_cfg, feat)
            for feat in FEATURES
        }
        changes = cm.compute_changes(st.session_state.cfg, CATALOG, desired)
        if not changes:
            flash("info", "Konfigürasyon zaten orijinal yedekle aynı — yazmaya gerek yok.")
            st.rerun()
        with st.status("Orijinal yedek araca geri yazılıyor...", expanded=True) as status:
            ok = write_changes(changes)
            if ok:
                status.update(label="Geri yükleme tamamlandı ✅", state="complete")
        if ok:
            flash("success", "Araç, orijinal fabrika yedeğine geri döndürüldü. ♻️")
            st.rerun()
    if col_no.button("✖️ Vazgeç", width="stretch"):
        st.rerun()


@st.dialog("🧹 Arıza Kodlarını Temizle")
def confirm_clear_dtc_dialog() -> None:
    st.markdown(
        "Tüm modüllere `14 FF FF FF (ClearDiagnosticInformation)` komutu gönderilecek "
        "ve arıza hafızası silinecek. Ardından sistem otomatik olarak **yeniden tarama** "
        "yapıp sonucu doğrulayacak."
    )
    st.info("Kalıcı bir donanım sorunu varsa kod, silindikten sonra geri gelebilir.", icon="💡")
    col_yes, col_no = st.columns(2)
    if col_yes.button("✅ Evet, Temizle", type="primary", width="stretch"):
        uds: UDSClient = st.session_state.uds
        with st.status("Arıza kodları temizleniyor...", expanded=True) as status:
            for module in DTC_MODULES:
                st.write(f"🧹 {MODULE_LABEL[module]} siliniyor (14 FF FF FF)...")
                try:
                    uds.clear_dtcs(module)
                except (UDSError, connection.ConnectionError_) as exc:
                    log(f"   {module} silme atlandı: {exc}")
            st.write("🔁 Doğrulama için yeniden taranıyor...")
            remaining = scan_dtcs_now()
            status.update(label="Temizleme ve doğrulama tamamlandı", state="complete")

        recurring = [d for d in remaining if enabled_feature_for_dtc(d["code"])]
        st.session_state.dtc_recurring = recurring
        if not remaining:
            flash("success", "✅ 0 Arıza Kodu — Sistem Temiz! Tüm modüller doğrulandı.")
        elif recurring:
            flash(
                "warning",
                "Bazı arıza kodları silindikten hemen sonra geri döndü. "
                "Aşağıdaki akıllı uyarıyı inceleyin.",
            )
        else:
            flash("warning", f"Silme sonrası {len(remaining)} kod hâlâ mevcut.")
        st.rerun()
    if col_no.button("✖️ Vazgeç", width="stretch"):
        st.rerun()


# ---------------------------------------------------------------------------
# Kenar çubuğu — Bağlantı ve mod seçimi
# ---------------------------------------------------------------------------
with st.sidebar:
    st.title(":material/cable: Bağlantı")
    mode_label = st.radio(
        "Çalışma modu",
        ["🧪 Simülasyon / Demo Modu", "🚗 Gerçek Araç (USB ELM327)"],
        disabled=st.session_state.connected,
        help="Simülasyon modu, araç bağlı olmadan tüm akışı gerçekçi şekilde çalıştırır.",
    )
    mode = "sim" if mode_label.startswith("🧪") else "real"

    port = None
    baud = "Otomatik"
    if mode == "real":
        ports = connection.scan_ports()
        if not connection.SERIAL_AVAILABLE:
            st.error("`pyserial` kurulu değil. Kurulum: `pip install pyserial`")
        elif not ports:
            st.warning("Aktif COM portu bulunamadı. Adaptörü takıp yenileyin.")
        options = [p["device"] for p in ports]
        labels = {p["device"]: f"{p['device']} — {p['description']}" for p in ports}
        if options:
            port = st.selectbox(
                "COM / USB portu",
                options,
                format_func=lambda d: labels.get(d, d),
                disabled=st.session_state.connected,
            )
        baud = st.selectbox(
            "Baudrate",
            ["Otomatik", "38400", "115200"],
            disabled=st.session_state.connected,
        )
        st.button("🔄 Portları Yenile", width="stretch", disabled=st.session_state.connected)
    else:
        st.caption("Sanal ECU donanım senaryosu:")
        hw_rain = st.toggle(
            "Yağmur/far sensörü donanımı mevcut",
            key="hw_rain",
            help="Kapalıyken 'Yağmur Sensörü' özelliği açılırsa araç B10AC arıza kodu üretir.",
        )
        hw_park = st.toggle(
            "Park asistanı donanımı mevcut",
            key="hw_park",
            help="Kapalıyken 'Park Sensörü Göstergesi' açılırsa araç U0231 arıza kodu üretir.",
        )
        # Simülatör çalışıyorsa donanım envanterini canlı güncelle
        if isinstance(st.session_state.transport, VirtualECU):
            st.session_state.transport.hardware["rain_sensor"] = hw_rain
            st.session_state.transport.hardware["park_assist"] = hw_park

    st.divider()
    if not st.session_state.connected:
        if st.button("🔌 Bağlan", type="primary", width="stretch"):
            do_connect(mode, port, baud)
    else:
        info = st.session_state.conn_info
        st.success("Bağlantı aktif", icon="✅")
        st.markdown(
            f"**Protokol:** {info.get('protocol', '—')}  \n"
            f"**Akü Voltajı (ATRV):** {info.get('voltage', '—')}"
        )
        st.markdown("**Tespit edilen modüller:**")
        for m in info.get("modules", []):
            st.markdown(f"- `{m}`")
        if st.button("⏏️ Bağlantıyı Kes", width="stretch"):
            do_disconnect()
            st.rerun()


# ---------------------------------------------------------------------------
# Üst başlık + KPI kartları
# ---------------------------------------------------------------------------
st.title(":material/directions_car: Araç Gizli Özellik Stüdyosu")
st.caption(
    "Ford Fiesta Mk6 (BCM/GEM & IPC) — As-Built gizli özellik aktivasyonu ve "
    "DTC arıza kodu yönetimi · UDS (ISO 14229) / OBD-II"
)

show_flash()

cfg = st.session_state.cfg
active_count = (
    sum(1 for f in FEATURES if cm.feature_enabled(cfg, f)) if cfg else None
)
desired_now = {
    f["id"]: st.session_state.get(f"feat_{f['id']}", None) for f in FEATURES
}
pending_changes = (
    cm.compute_changes(
        cfg,
        CATALOG,
        {k: v for k, v in desired_now.items() if v is not None},
    )
    if cfg
    else []
)
dtcs = st.session_state.dtcs
active_dtc_count = (
    sum(1 for d in dtcs if d["status"] == "Aktif") if dtcs is not None else None
)

if st.session_state.connected:
    conn_value = "Simülasyon" if st.session_state.conn_info.get("mode") == "sim" else str(
        st.session_state.conn_info.get("port")
    )
    conn_delta = "Bağlı"
else:
    conn_value, conn_delta = "Bağlı Değil", None

with st.container(horizontal=True):
    st.metric("🔌 Bağlantı Durumu", conn_value, delta=conn_delta, border=True)
    st.metric(
        "✨ Aktif Gizli Özellik",
        "—" if active_count is None else f"{active_count} / {len(FEATURES)}",
        border=True,
    )
    st.metric(
        "🟠 Bekleyen Değişiklik",
        len(pending_changes),
        delta="Onay bekliyor" if pending_changes else None,
        delta_color="off" if pending_changes else "normal",
        border=True,
    )
    st.metric(
        "🚨 Aktif Arıza Kodu (DTC)",
        "—" if active_dtc_count is None else active_dtc_count,
        delta=(
            "Arıza tespit edildi"
            if active_dtc_count
            else ("Sistem temiz" if active_dtc_count == 0 else None)
        ),
        delta_color="inverse" if active_dtc_count else "normal",
        border=True,
    )

# Sekme seçimi (st.tabs rerun'da seçimi koruyamadığı için segmented control kullanıldı)
nav = st.segmented_control(
    "Görünüm",
    [":material/tune: Gizli Özellikler", ":material/report: Arıza Kodları (DTC)"],
    key="nav_tab",
    default=":material/tune: Gizli Özellikler",
    label_visibility="collapsed",
)
show_dtc_tab = nav is not None and "Arıza" in nav

# ---------------------------------------------------------------------------
# Sekme 1 — Gizli Özellik Konfigürasyonu
# ---------------------------------------------------------------------------
if not show_dtc_tab:
    if not st.session_state.connected or not cfg:
        st.info(
            "Başlamak için sol menüden **Simülasyon Modu** veya **Gerçek Araç** "
            "bağlantısı kurun. Bağlantı sonrası mevcut konfigürasyon otomatik okunur "
            "ve orijinal yedek alınır.",
            icon="👈",
        )
    else:
        # Yedek rozeti + geri yükleme
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(
                f":green-badge[✅ Orijinal Yedek Alındı] "
                f"`{st.session_state.backup_path.name}`"
            )
            restore_clicked = st.button(
                "♻️ Fabrika Ayarlarına Geri Dön (Restore)", key="restore_btn"
            )
        if restore_clicked:
            confirm_restore_dialog()

        st.write("")

        # Özellik kartları — modüle göre gruplu
        for module in ["BCM", "IPC"]:
            feats = [f for f in FEATURES if f["module"] == module]
            if not feats:
                continue
            st.subheader(MODULE_LABEL[module])
            did_hex_map = {
                d: cm.hex_bytes(cfg[module][d]) for d in {f["did"] for f in feats}
            }
            st.caption(
                " · ".join(f"DID `{d}` = `{v}`" for d, v in sorted(did_hex_map.items()))
            )
            cols = st.columns(2)
            for i, feat in enumerate(feats):
                with cols[i % 2], st.container(border=True):
                    top_l, top_r = st.columns([4, 1], vertical_alignment="center")
                    with top_l:
                        risk_badge = (
                            ":orange-badge[⚠️ Orta — Donanım Bağımlı]"
                            if feat["risk_level"].startswith("Orta")
                            else ":green-badge[Düşük Risk]"
                        )
                        current = cm.feature_enabled(cfg, feat)
                        state_badge = (
                            ":green-badge[AÇIK]" if current else ":gray-badge[KAPALI]"
                        )
                        st.markdown(f"**{feat['name']}**  {state_badge} {risk_badge}")
                    with top_r:
                        st.toggle(
                            "Aktif",
                            key=f"feat_{feat['id']}",
                            label_visibility="collapsed",
                        )
                    st.caption(feat["description"])
                    st.caption(
                        f"`{feat['module']} · DID {feat['did']} · Bayt {feat['byte_index']} · "
                        f"Maske {feat['bit_mask']}`"
                    )
                    if feat["hardware_requirement"]:
                        st.caption(f":orange[⚠️ {feat['hardware_requirement']}]")

        st.divider()
        if pending_changes:
            st.warning(
                f"**{len(pending_changes)} bekleyen değişiklik var.** Değişiklikler "
                "henüz araca yazılmadı — önce özet ekranında onaylamanız gerekir.",
                icon="🟠",
            )
            c1, c2 = st.columns([1, 1])
            if c1.button(
                "💾 Değişiklikleri Kaydet ve Araca Yaz",
                type="primary",
                width="stretch",
            ):
                confirm_write_dialog(pending_changes)
            if c2.button("↩️ Değişiklikleri Geri Al", width="stretch"):
                st.session_state.pending_toggle_sync = True
                st.rerun()
        else:
            st.success(
                "Tüm ayarlar araçtaki mevcut konfigürasyonla senkron. ✅", icon="🟢"
            )

# ---------------------------------------------------------------------------
# Sekme 2 — Arıza Kodu (DTC) Tarayıcı ve Temizleyici
# ---------------------------------------------------------------------------
else:
    if not st.session_state.connected:
        st.info("Arıza taraması için önce sol menüden bağlantı kurun.", icon="👈")
    else:
        b1, b2 = st.columns(2)
        if b1.button("🔍 Arıza Kodlarını Tara", type="primary", width="stretch"):
            with st.status("Modüller taranıyor...", expanded=True) as status:
                found = scan_dtcs_now()
                status.update(
                    label=f"Tarama tamamlandı — {len(found)} kod bulundu",
                    state="complete",
                )
            st.session_state.dtc_recurring = []
            st.rerun()
        if b2.button(
            "🧹 Arıza Kodlarını Temizle",
            width="stretch",
            disabled=st.session_state.dtcs is None,
        ):
            confirm_clear_dtc_dialog()

        st.write("")
        dtcs = st.session_state.dtcs
        if dtcs is None:
            st.info(
                "Henüz tarama yapılmadı. **Arıza Kodlarını Tara** butonuyla tüm "
                "modülleri (BCM · IPC · PCM) tarayabilirsiniz.",
                icon="🔍",
            )
        elif not dtcs:
            st.success(
                f"✅ **0 Arıza Kodu — Sistem Temiz** "
                f"(Son tarama: {st.session_state.dtc_scan_time})",
                icon="🟢",
            )
        else:
            st.markdown(
                f":red-badge[🚨 {len(dtcs)} Arıza Kodu Tespit Edildi] "
                f"· Son tarama: {st.session_state.dtc_scan_time}"
            )

            # Akıllı uyarı: silinen kod geri geldiyse ve sebebi açık bir özellikse
            for d in st.session_state.dtc_recurring:
                feat = enabled_feature_for_dtc(d["code"])
                if feat:
                    st.warning(
                        f"**`{d['code']}` silindikten sonra geri döndü!** Bu arıza kodu, "
                        f"az önce aktif ettiğiniz **{feat['name']}** ayarının aracınızdaki "
                        "eksik bir donanımı aramasından kaynaklanıyor olabilir. "
                        "**Özelliği kapatıp tekrar silmeyi deneyin.**",
                        icon="💡",
                    )

            status_badge = {
                "Aktif": "🔴 Aktif",
                "Beklemede": "🟠 Beklemede",
                "Geçmiş": "⚪ Geçmiş",
            }
            for d in dtcs:
                with st.container(border=True):
                    h1, h2, h3 = st.columns([1, 2, 1], vertical_alignment="center")
                    h1.markdown(f"### `{d['code']}`")
                    h2.markdown(
                        f"**{d['desc']}**  \n{MODULE_LABEL.get(d['module'], d['module'])}"
                    )
                    h3.markdown(f"**{status_badge.get(d['status'], d['status'])}**")
                    st.caption(f"**Olası sebep:** {d['cause']}")
                    feat = enabled_feature_for_dtc(d["code"])
                    if feat:
                        st.caption(
                            f":orange[💡 İpucu: Bu kod, şu an açık olan "
                            f"**{feat['name']}** özelliğiyle ilişkili olabilir.]"
                        )

# ---------------------------------------------------------------------------
# Canlı işlem günlüğü
# ---------------------------------------------------------------------------
st.divider()
with st.expander("📟 İşlem Günlüğü — UDS/OBD komut akışı", expanded=False):
    if st.session_state.logs:
        st.code("\n".join(st.session_state.logs[-120:]), language="text")
    else:
        st.caption("Henüz işlem yapılmadı. Bağlantı kurduğunuzda komut akışı burada görünür.")
