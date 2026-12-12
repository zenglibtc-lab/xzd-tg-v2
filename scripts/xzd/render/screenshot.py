"""跨平台截图执行器：优先调用可移植 card_shot.js (Playwright+Edge/Chrome)，支持无 Node 时浏览器兜底。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Optional

from xzd import config


def find_browser_executable() -> Optional[str]:
    candidates = [
        os.environ.get("XZD_EDGE_PATH"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def find_node_executable() -> Optional[str]:
    candidates = [
        os.environ.get("XZD_NODE_PATH"),
        shutil.which("node"),
        str(Path.home() / ".workbuddy" / "binaries" / "node" / "versions" / "22.12.0" / "node.exe"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def find_playwright_dir() -> Optional[str]:
    candidates = [
        os.environ.get("XZD_NODE_MODULES"),
        str(config.SKILL_ROOT / "node_modules"),
        str(Path.home() / ".workbuddy" / "binaries" / "node" / "workspace" / "node_modules"),
    ]
    for c in candidates:
        if c and os.path.isdir(os.path.join(c, "playwright")):
            return c
    return None


def capture_png(html_path: Path, png_path: Path, width: int = 1200, strict: bool = True) -> Dict[str, str]:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    node = find_node_executable()
    pw_dir = find_playwright_dir()
    browser = find_browser_executable()
    shot_js = config.SCRIPTS_DIR / "card_shot.js"

    if node and pw_dir and shot_js.exists():
        env = os.environ.copy()
        env["XZD_NODE_MODULES"] = pw_dir
        if browser:
            env["XZD_EDGE_PATH"] = browser
        cmd = [node, str(shot_js), str(html_path), str(png_path), str(width)]
        if strict:
            cmd.append("--strict")
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        if proc.returncode != 0:
            raise RuntimeError(
                f"card_shot.js 截图或审计失败 (exit={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
            )
        if not png_path.exists() or png_path.stat().st_size < 10_000:
            raise RuntimeError(f"生成的 PNG 异常过小或缺失: {png_path}")
        return {"engine": "playwright", "stdout": proc.stdout.strip(), "png": str(png_path)}

    # 无 Playwright 时回退 Edge/Chrome 无头截图
    if browser:
        url = html_path.resolve().as_uri()
        cmd = [
            browser, "--headless", "--disable-gpu", "--no-sandbox",
            f"--window-size={width},3600",
            f"--screenshot={str(png_path.resolve())}",
            url,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        if proc.returncode != 0 or not png_path.exists() or png_path.stat().st_size < 10_000:
            raise RuntimeError(f"浏览器无头截图失败: {proc.stderr}")
        return {"engine": Path(browser).name, "stdout": "headless fallback ok", "png": str(png_path)}

    raise RuntimeError("未找到可用的 Node/Playwright 或 Edge/Chrome 截图环境，请运行 cli.py doctor 检查")
