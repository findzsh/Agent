"""以应用机器人身份调用官方 lark-cli（larksuite/cli）的薄封装。

- 不读写用户自己的 `~/.lark-cli` 配置，不碰系统钥匙串：每次调用都用隔离的配置目录，
  并通过环境变量注入 APP_ID 与现成的 tenant_access_token（实测只给 APP_SECRET 会报 token_missing）。
- 找不到二进制时 `available()` 返回 False，调用方退回 fs-wiki 的旧实现。
- 设 `FS_WIKI_LARK_CLI=off` 可强制不用 lark-cli；设为可执行文件路径可指定二进制。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

# 升级 lark-cli 只改这里，然后执行 python3 larkcli.py install
PINNED_VERSION = "1.0.99"

_HERE = Path(__file__).resolve().parent
_IS_WINDOWS = os.name == "nt"
_BIN_NAME = "lark-cli.exe" if _IS_WINDOWS else "lark-cli"
_TIMEOUT_SEC = 180


class LarkCliError(RuntimeError):
    pass


def vendor_dir() -> Path:
    return _HERE / "vendor" / "lark-cli"


def vendored_binary() -> Path:
    return vendor_dir() / "node_modules" / "@larksuite" / "cli" / "bin" / _BIN_NAME


def find_binary() -> Optional[Path]:
    override = os.environ.get("FS_WIKI_LARK_CLI", "").strip()
    if override.lower() in ("off", "0", "false", "no"):
        return None
    if override:
        p = Path(override)
        return p if p.is_file() else None
    if vendored_binary().is_file():
        return vendored_binary()
    found = shutil.which("lark-cli")
    return Path(found) if found else None


def available() -> bool:
    return find_binary() is not None


def _runtime_config_dir() -> Path:
    d = _HERE / ".lark-cli-runtime"
    try:
        d.mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        d = Path(tempfile.gettempdir()) / "fs-wiki-lark-cli-runtime"
        d.mkdir(parents=True, exist_ok=True)
        return d


def _env(app_id: str, tenant_token: str) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("LARKSUITE_CLI_")}
    env.update({
        "LARKSUITE_CLI_CONFIG_DIR": str(_runtime_config_dir()),
        "LARKSUITE_CLI_APP_ID": app_id,
        "LARKSUITE_CLI_TENANT_ACCESS_TOKEN": tenant_token,
        "LARKSUITE_CLI_BRAND": "feishu",
        "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1",
        "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1",
    })
    return env


def _parse_json_output(out: Optional[str]) -> Optional[dict]:
    """取输出里的 JSON 对象；前后可能混有提示行，取第一个 `{` 到最后一个 `}`。"""
    s = out or ""
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(s[start:end + 1])
    except json.JSONDecodeError:
        return None


def run(args: List[str], *, app_id: str, tenant_token: str,
        files: Optional[Dict[str, str]] = None) -> dict:
    """执行 `lark-cli <args> --as bot`，成功返回 data，失败抛 LarkCliError。

    files: {文件名: 内容}，写进临时目录并作为子进程 cwd；参数里用 `@./文件名` 引用
    （lark-cli 只接受当前目录下的相对路径）。
    """
    binary = find_binary()
    if binary is None:
        raise LarkCliError("lark-cli 不可用")
    with tempfile.TemporaryDirectory(prefix="fs-wiki-") as cwd:
        for name, content in (files or {}).items():
            Path(cwd, name).write_text(content, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(binary), *args, "--as", "bot"],
                cwd=cwd, env=_env(app_id, tenant_token),
                capture_output=True, text=True, encoding="utf-8",
                timeout=_TIMEOUT_SEC,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LarkCliError(f"lark-cli 执行失败: {e}") from e
    # 成功结果写在 stdout；失败时（非零退出）错误 JSON 写在 stderr、stdout 为空（2026-11 实测）
    payload = _parse_json_output(proc.stdout) or _parse_json_output(proc.stderr)
    if payload is None:
        raise LarkCliError(
            f"lark-cli 输出不是 JSON (exit={proc.returncode}): "
            f"{(proc.stdout or proc.stderr or '').strip()[:500]}")
    # 官方约定：成功看 ok == true，不看 code
    if payload.get("ok") is not True:
        err = payload.get("error") or {}
        raise LarkCliError(
            f"lark-cli {' '.join(args[:2])} 失败: "
            f"{err.get('type', '')}/{err.get('subtype', '')}/{err.get('code', '')} {err.get('message', '')} "
            f"{err.get('hint', '')}".strip())
    data = payload.get("data") or {}
    if isinstance(data, dict) and data.get("result") in ("partial_success", "failed"):
        raise LarkCliError(f"lark-cli {' '.join(args[:2])} 结果为 {data['result']}: "
                           f"{json.dumps(data.get('warnings') or [], ensure_ascii=False)}")
    return data


def version() -> Optional[str]:
    binary = find_binary()
    if binary is None:
        return None
    try:
        out = subprocess.run([str(binary), "--version"], capture_output=True,
                             text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.strip().split()[-1] if out.strip() else None


def install() -> int:
    """把锁定版本装到 <skill>/vendor/lark-cli；已是锁定版则跳过。不全局安装、不装官方 skill。"""
    if vendored_binary().is_file() and version() == PINNED_VERSION:
        print(f"✓ lark-cli {PINNED_VERSION} 已安装")
        return 0
    npm = shutil.which("npm")
    if not npm:
        print("⚠ npm 不在 PATH，跳过 lark-cli 安装（fs-wiki 降级运行）。装 Node.js 后重试", file=sys.stderr)
        return 1
    vendor_dir().mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([npm, "install", "--prefix", str(vendor_dir()), "--no-fund",
                           "--no-audit", "--silent", f"@larksuite/cli@{PINNED_VERSION}"])
    if proc.returncode == 0 and vendored_binary().is_file():
        print(f"✓ lark-cli {PINNED_VERSION} 已安装到 {vendor_dir()}")
        return 0
    print(f"⚠ lark-cli 安装失败（fs-wiki 降级运行）。手动重试：npm install --prefix "
          f"\"{vendor_dir()}\" @larksuite/cli@{PINNED_VERSION}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    # python3 larkcli.py install|pinned|version|path
    cmd = sys.argv[1] if len(sys.argv) > 1 else "pinned"
    if cmd == "install":
        sys.exit(install())
    elif cmd == "pinned":
        print(PINNED_VERSION)
    elif cmd == "version":
        print(version() or "")
    elif cmd == "path":
        print(find_binary() or "")
    else:
        sys.exit(f"unknown: {cmd}")
