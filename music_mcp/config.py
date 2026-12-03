"""配置加载：环境变量 + mcp_config.json（已废弃 .env）。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_mcp_config_env() -> None:
    """单独运行 python -m music_mcp 时，也从 mcp_config.json 补充未设置的环境变量。"""
    candidates = []
    if os.getenv("MCP_CONFIG"):
        candidates.append(Path(os.getenv("MCP_CONFIG", "")))
    candidates.extend([Path.cwd() / "mcp_config.json", PROJECT_ROOT / "mcp_config.json"])
    for cfg_path in candidates:
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            break
        # 优先读取 xiaozhi-music，其次遍历第一个带 env 的服务
        ordered = []
        if "xiaozhi-music" in servers:
            ordered.append(servers["xiaozhi-music"])
        ordered.extend(v for k, v in servers.items() if k != "xiaozhi-music")
        for srv in ordered:
            env_map = srv.get("env") if isinstance(srv, dict) else None
            if isinstance(env_map, dict):
                for k, v in env_map.items():
                    if k and v is not None and k not in os.environ:
                        os.environ[str(k)] = str(v)
        break


_load_mcp_config_env()


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    v = os.getenv(name)
    if not v:
        return default
    try:
        return int(v)
    except ValueError:
        return default


@dataclass
class Settings:
    enabled_sources: List[str] = field(
        default_factory=lambda: [s.strip() for s in os.getenv("MUSIC_SOURCES", "kuwo,netease,migu,kugou,qq").split(",") if s.strip()]
    )
    source_timeout: int = _int("SOURCE_TIMEOUT", 15)
    http_proxy: Optional[str] = os.getenv("HTTP_PROXY") or os.getenv("HTTPS_PROXY")
    user_agent: str = os.getenv(
        "USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    )
    # 播放地址解析时的候选尝试次数（含失败自动换下一首）
    max_resolve_tries: int = _int("MAX_RESOLVE_TRIES", 8)
    # resource/read 分页大小上限（字节）
    max_page_size: int = _int("MAX_PAGE_SIZE", 1024 * 1024)
    # 本地播放器：none / mpv / vlc
    local_player: str = os.getenv("LOCAL_PLAYER", "none").strip().lower()
    auto_play_local: bool = _bool("AUTO_PLAY_LOCAL", False)
    # 自定义聚合音乐 API（如自建的 lx-music-api-server），留空则禁用
    custom_api_base: Optional[str] = os.getenv("CUSTOM_API_BASE") or None
    # Go 本地持久化曲库地址（例如 http://127.0.0.1:8090），留空则禁用
    local_library_enabled: bool = _bool("LOCAL_LIBRARY_ENABLED", True)
    local_library_url: Optional[str] = os.getenv("LOCAL_LIBRARY_URL", "").strip().rstrip("/") or None
    local_library_timeout: int = _int("LOCAL_LIBRARY_TIMEOUT", 4)
    cache_dir: Path = Path(os.getenv("CACHE_DIR", str(PROJECT_ROOT / "cache")))
    # SQLite 双层缓存与限流配置：搜索默认缓存 2 天，播放直链默认缓存 15 分钟
    search_cache_ttl: int = _int("SEARCH_CACHE_TTL", 2 * 24 * 3600)
    play_url_cache_ttl: int = _int("PLAY_URL_CACHE_TTL", 15 * 60)
    source_min_interval_ms: int = _int("SOURCE_MIN_INTERVAL_MS", 400)
    log_level: str = os.getenv("LOG_LEVEL", "INFO").strip().upper()


settings = Settings()