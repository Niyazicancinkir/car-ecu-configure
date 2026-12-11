"""As-Built / DID konfigürasyon yönetimi."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = PROJECT_ROOT / "data" / "features_catalog.json"
BACKUP_DIR = PROJECT_ROOT / "backups"


def load_catalog() -> dict:
    """data/features_catalog.json dosyasını yükler."""
    with open(CATALOG_PATH, encoding="utf-8") as f:
        return json.load(f)


def unique_dids(catalog: dict) -> list[tuple[str, str]]:
    """Katalogdaki benzersiz (modül, DID) çiftlerini döndürür."""
    seen: list[tuple[str, str]] = []
    for feat in catalog["features"]:
        key = (feat["module"], feat["did"])
        if key not in seen:
            seen.append(key)
    return seen


def is_mapped(feat: dict) -> bool:
    """Özelliğin bit adresi (blok/bayt/maske) çıkarılmış mı? Haritasızlar kilitlidir."""
    return bool(feat.get("mapped")) and feat.get("did") is not None


def is_feature_available(cfg: dict, feat: dict) -> bool:
    """Özelliğin bağlı olduğu bloğun araçtan okunup okunamadığını kontrol eder."""
    if not is_mapped(feat):
        return False
    return feat["module"] in cfg and feat["did"] in cfg[feat["module"]]


def feature_enabled(cfg: dict, feat: dict) -> bool:
    """Konfigürasyon baytlarına bakarak özelliğin açık olup olmadığını çözer."""
    if not is_feature_available(cfg, feat):
        return False
    data = cfg[feat["module"]][feat["did"]]
    if feat["byte_index"] >= len(data):
        return False
    mask = int(feat["bit_mask"], 16)
    return bool(data[feat["byte_index"]] & mask)


def set_feature(cfg: dict, feat: dict, enabled: bool) -> None:
    """İlgili baytta özelliğin bitini açar/kapatır (yerinde değiştirir)."""
    if not is_feature_available(cfg, feat):
        return
    data = cfg[feat["module"]][feat["did"]]
    if feat["byte_index"] >= len(data):
        return
    mask = int(feat["bit_mask"], 16)
    if enabled:
        data[feat["byte_index"]] |= mask
    else:
        data[feat["byte_index"]] &= (~mask) & 0xFF


def hex_bytes(values: list[int]) -> str:
    """[4, 16] -> '04 10' biçiminde okunabilir hex dizgisi."""
    return " ".join(f"{b:02X}" for b in values)


def compute_changes(cfg: dict, catalog: dict, desired: dict[str, bool]) -> list[dict]:
    """Mevcut konfig ile kullanıcının arayüzde seçtiği durumlar arasındaki farkı üretir."""
    changes = []
    for feat in catalog["features"]:
        if not is_feature_available(cfg, feat):
            continue
        fid = feat["id"]
        current = feature_enabled(cfg, feat)
        wanted = desired.get(fid, current)
        if wanted == current:
            continue
        old_byte = cfg[feat["module"]][feat["did"]][feat["byte_index"]]
        mask = int(feat["bit_mask"], 16)
        new_byte = (old_byte | mask) if wanted else (old_byte & (~mask) & 0xFF)
        changes.append(
            {
                "id": fid,
                "name": feat["name"],
                "module": feat["module"],
                "did": feat["did"],
                "byte_index": feat["byte_index"],
                "old_state": "Açık" if current else "Kapalı",
                "new_state": "Açık" if wanted else "Kapalı",
                "enabled": wanted,
                "hex_change": f"0x{old_byte:02X} → 0x{new_byte:02X}",
                "hardware_requirement": feat.get("hardware_requirement"),
                "hw_key": feat.get("hw_key"),
                "dtc_on_missing_hw": feat.get("dtc_on_missing_hw"),
                "feature": feat,
            }
        )
    return changes


def apply_changes_to_cfg(cfg: dict, changes: list[dict]) -> dict:
    """Değişiklik listesini kopya bir konfigürasyona uygular ve döndürür."""
    new_cfg = deepcopy(cfg)
    for ch in changes:
        set_feature(new_cfg, ch["feature"], ch["enabled"])
    return new_cfg


def save_backup(cfg: dict, note: str = "Orijinal araç konfigürasyonu") -> Path:
    """Konfigürasyonu timestamp'li JSON olarak backups/ klasörüne kaydeder."""
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = BACKUP_DIR / f"backup_{stamp}.json"
    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "note": note,
        "config": cfg,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return path


def load_backup(path: Path) -> dict:
    """Yedek dosyasındaki konfigürasyonu okur."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)["config"]


def list_backups() -> list[Path]:
    """Mevcut yedek dosyalarını yeniden eskiye sıralı döndürür."""
    if not BACKUP_DIR.exists():
        return []
    return sorted(BACKUP_DIR.glob("backup_*.json"), reverse=True)