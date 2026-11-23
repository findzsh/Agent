"""fs-wiki 独立运行所需的飞书开放平台客户端与配置读取（不依赖其他项目）。

凭据查找顺序（先找到先用）：
  1. 环境变量 LARK_APP_ID / LARK_APP_SECRET
  2. 环境变量 FS_WIKI_ENV 指定的 dotenv 文件
  3. 本 skill 目录下的 .env（权限 600，不随 skill 分发）
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

SKILL_DIR = Path(__file__).resolve().parent
HOST = "https://open.feishu.cn"

_token_cache: dict = {"value": None, "expires_at": 0}
_env_cache: Optional[dict] = None


def _parse_env_file(path: Path) -> dict:
    out: dict = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        k, sep, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        if sep and k.strip() and v:
            out[k.strip()] = v
    return out


def env_file() -> Path:
    custom = os.environ.get("FS_WIKI_ENV", "").strip()
    return Path(custom).expanduser() if custom else SKILL_DIR / ".env"


def cred_get(key: str, default: Optional[str] = None) -> str:
    global _env_cache
    val = (os.environ.get(key) or "").strip()
    if val:
        return val
    if _env_cache is None:
        _env_cache = _parse_env_file(env_file())
    val = _env_cache.get(key, "")
    if val:
        return val
    if default is not None:
        return default
    sys.exit(f"[fs-wiki] 缺少 {key}：设环境变量，或写进 {env_file()}（参考同目录 .env.example）")


# 团队租户的飞书网页域名，拼 wiki 节点链接用；换租户设 FEISHU_WIKI_WEB_BASE
def wiki_url(node_token: str) -> str:
    base = cred_get("FEISHU_WIKI_WEB_BASE", "https://www.feishu.cn/wiki/")
    return f"{base.rstrip('/')}/{node_token}"


def http(method: str, path: str, token: Optional[str] = None, body=None, query=None) -> dict:
    url = HOST + path
    if query:
        url += "?" + urlencode(query)
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"code": -1, "msg": f"HTTP {e.code}"}


def tenant_access_token(*, force_refresh: bool = False) -> str:
    now = time.time()
    if not force_refresh and _token_cache["value"] and _token_cache["expires_at"] - 60 > now:
        return _token_cache["value"]
    r = http("POST", "/open-apis/auth/v3/tenant_access_token/internal",
             body={"app_id": cred_get("LARK_APP_ID"), "app_secret": cred_get("LARK_APP_SECRET")})
    if r.get("code") != 0:
        sys.exit(f"tenant_access_token error: {r}")
    _token_cache["value"] = r["tenant_access_token"]
    _token_cache["expires_at"] = now + int(r.get("expire", 7200))
    return _token_cache["value"]


# ---- --doc-class 三级目录：读业务 workspace 的 .repo/repo_config.json ----------

DOC_CLASSES = ("requirement", "design", "project", "develop", "test")
DOC_CLASS_WIKI_LABELS = {"requirement": "需求", "design": "设计", "project": "项目",
                         "develop": "开发", "test": "测试"}


def _find_workspace_root(start: Optional[Path] = None) -> Optional[Path]:
    cur = (start or Path.cwd()).resolve()
    for p in [cur, *cur.parents]:
        if (p / ".repo" / "repo_config.json").is_file():
            return p
    return None


def _wiki_section(root: Path) -> dict:
    """team 文件的 wiki 段，再用 .local.json 里非空的值覆盖。"""
    merged: dict = {}
    for name in ("repo_config.json", "repo_config.local.json"):
        p = root / ".repo" / name
        if p.is_file():
            wiki = (json.loads(p.read_text(encoding="utf-8")).get("wiki") or {})
            merged.update({k: v for k, v in wiki.items() if v not in ("", None, [])})
    return merged


def resolve_wiki_parent(doc_class: str, workspace_root: Optional[Path] = None) -> dict:
    if doc_class not in DOC_CLASSES:
        raise ValueError(f"unknown doc_class {doc_class!r}; expected one of {DOC_CLASSES}")
    label = DOC_CLASS_WIKI_LABELS[doc_class]
    root = workspace_root or _find_workspace_root()
    wiki = _wiki_section(root) if root else {}
    explicit = str(wiki.get(f"{doc_class}_root_node") or "").strip()
    if explicit:
        return {"node_token": explicit, "source": "doc_class", "category_label": label}
    project = str(wiki.get("project_wiki_node_token") or "").strip()
    if project:
        return {"node_token": project, "source": "root", "category_label": label}
    return {"node_token": "", "source": "default", "category_label": label}
