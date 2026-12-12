"""原子读写、滚动备份、快照与缓存持久化。"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from xzd import config


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json_atomic(path: Path, obj: Any, indent: int = 1) -> Any:
    """原子落盘（临时文件 -> replace）+ 写后回读断言。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(obj, ensure_ascii=False, indent=indent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    back = read_json(path)
    if back is None:
        raise IOError(f"写后回读失败: {path}")
    return back


def backup_file(path: Path, keep: int = 5) -> Optional[Path]:
    if not path.exists():
        return None
    bdir = config.history_dir() / "_backups"
    bdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = bdir / f"{path.stem}.{ts}{path.suffix}"
    shutil.copy2(str(path), str(dst))
    all_baks = sorted(bdir.glob(f"{path.stem}.*{path.suffix}"))
    for old in all_baks[:-keep]:
        old.unlink(missing_ok=True)
    return dst


def snapshot_path(date: str) -> Path:
    return config.snapshots_dir() / f"{date}.json"


def load_snapshot(date: str) -> Optional[Dict[str, Any]]:
    return read_json(snapshot_path(date))


def save_snapshot(snapshot: Dict[str, Any]) -> Path:
    p = snapshot_path(snapshot["date"])
    write_json_atomic(p, snapshot)
    return p


def signals_path() -> Path:
    return config.history_dir() / "signals.json"


def load_signals() -> List[Dict[str, Any]]:
    obj = read_json(signals_path(), {"signals": []})
    return list(obj.get("signals") or [])


def save_signals(signals: List[Dict[str, Any]], make_backup: bool = True) -> Path:
    p = signals_path()
    if make_backup and p.exists():
        backup_file(p)
    ordered = sorted(signals, key=lambda x: x.get("date", ""))
    write_json_atomic(p, {"algo_version": config.load_config()["algo_version"], "signals": ordered})
    return p


def upsert_signal(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    sigs = [s for s in load_signals() if s.get("date") != entry.get("date")]
    sigs.append(entry)
    sigs.sort(key=lambda x: x.get("date", ""))
    save_signals(sigs)
    return sigs


def load_cache(name: str) -> Dict[str, Any]:
    return read_json(config.history_dir() / name, {})


def save_cache(name: str, data: Dict[str, Any]) -> Path:
    p = config.history_dir() / name
    write_json_atomic(p, data)
    return p


def load_journal() -> List[Dict[str, Any]]:
    obj = read_json(config.journal_dir() / "trades.json", {"trades": []})
    return list(obj.get("trades") or [])


def save_journal(trades: List[Dict[str, Any]]) -> Path:
    p = config.journal_dir() / "trades.json"
    write_json_atomic(p, {"trades": trades})
    return p
