from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from .paths import app_dir

BASE_DIR = app_dir()


class Settings(BaseSettings):
    """运行配置，来源优先级：环境变量 > .env > 默认值。前缀 SCC_。"""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_prefix="SCC_",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8899

    # 浏览器
    headless: bool = False
    browser_channel: str = "chrome"
    # 用 CDP 接管本机真实 Chrome：Playwright 启动的浏览器带自动化指纹，
    # 抖音会直接弹验证码且人工都过不去
    use_cdp: bool = True
    cdp_port_base: int = 9222
    cdp_connect_timeout: float = 30.0
    profile_dir: str = "profiles"
    page_timeout: int = 45
    nav_timeout: int = 60
    login_timeout: int = 180

    # 限速（秒）
    min_delay: float = 1.2
    max_delay: float = 2.6
    content_gap: float = 3.0

    # 默认采集量
    max_contents: int = 50
    max_comments: int = 300

    # 存储
    data_dir: str = "data"
    db_path: str = "data/collector.db"

    def path_of(self, relative: str | Path) -> Path:
        """把配置里的相对路径解析成项目根目录下的绝对路径。"""
        p = Path(relative)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def profile_root(self) -> Path:
        return self.path_of(self.profile_dir)

    @property
    def data_root(self) -> Path:
        return self.path_of(self.data_dir)

    @property
    def db_file(self) -> Path:
        p = Path(self.db_path)
        return p if p.is_absolute() else BASE_DIR / p


@lru_cache
def get_settings() -> Settings:
    return Settings()
