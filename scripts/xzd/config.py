"""配置加载与动态路径解析（零硬编码本机路径，支持 XZD_* 环境变量覆盖）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict


SKILL_ROOT: Path = Path(__file__).resolve().parents[2]
SCRIPTS_DIR: Path = SKILL_ROOT / "scripts"
TEMPLATES_DIR: Path = SKILL_ROOT / "templates"
REFERENCES_DIR: Path = SKILL_ROOT / "references"


def get_data_dir() -> Path:
    env = os.environ.get("XZD_DATA_DIR")
    return Path(env) if env else (SKILL_ROOT / "data")


def get_output_dir() -> Path:
    env = os.environ.get("XZD_OUTPUT_DIR")
    return Path(env) if env else (SKILL_ROOT / "outputs")


def snapshots_dir() -> Path:
    return get_data_dir() / "snapshots"


def history_dir() -> Path:
    return get_data_dir() / "history"


def journal_dir() -> Path:
    return get_data_dir() / "journal"


def cards_dir() -> Path:
    return get_output_dir() / "cards"


def backtest_dir() -> Path:
    return get_output_dir() / "backtest"


def load_config() -> Dict[str, Any]:
    cfg_path = Path(os.environ.get("XZD_CONFIG_PATH") or (SKILL_ROOT / "config.json"))
    with open(cfg_path, "r", encoding="utf-8-sig") as f:
        return json.load(f)
