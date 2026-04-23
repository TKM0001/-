"""
Decision-Dashboard 全局配置管理

基于 pydantic-settings，拒绝所有魔法字符串。
所有环境变量、业务阈值均通过此类集中定义。
支持 SQLite（默认）和 MySQL 双模式。
"""

from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class LlmConfig(BaseSettings):
    """LLM 大模型配置"""

    model_config = SettingsConfigDict(
        env_prefix="OPENAI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_key: str = "sk-your-api-key-here"
    model: str = "gpt-4o-mini"
    base_url: str = ""  # 留空则使用 OpenAI 默认地址
    temperature: float = 0.1


class FeishuConfig(BaseSettings):
    """飞书应用配置"""

    model_config = SettingsConfigDict(
        env_prefix="FEISHU_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_id: str = "cli_xxxxxxxxxx"
    app_secret: str = "xxxxxxxxxxxxxxxxxxxxxxxx"
    webhook_url: str = ""


class MysqlConfig(BaseSettings):
    """MySQL 数据库配置（三库模式：客服/销售/财务各一个独立数据库）"""

    model_config = SettingsConfigDict(
        env_prefix="MYSQL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = True          # True=使用MySQL, False=回退SQLite
    host: str = "localhost"
    port: int = 3306
    user: str = "root"
    password: str = "123456"

    # 三库独立数据库名
    db_cs: str = "db_cs"           # 客服域数据库
    db_sales: str = "db_sales"     # 销售域数据库
    db_finance: str = "db_finance" # 财务域数据库

    def get_db_name(self, domain: str) -> str:
        """根据域名称获取对应的数据库名"""
        mapping = {
            "cs": self.db_cs,
            "sales": self.db_sales,
            "finance": self.db_finance,
        }
        return mapping.get(domain.lower(), self.db_cs)


class Settings(BaseSettings):
    """全局应用配置（统一入口）"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # 忽略 OPENAI_* / FEISHU_* / MYSQL_* 等由子类消费的变量
    )

    # ---- SQL 执行安全阈值 ----
    sql_result_limit: int = 50          # 单次查询最大返回行数
    max_retry: int = 3                  # SQL 错误最大重试次数

    # ---- 危险 SQL 关键字（写操作拦截）----
    dangerous_keywords: List[str] = [
        "DROP", "DELETE", "UPDATE", "INSERT",
        "ALTER", "TRUNCATE", "CREATE", "EXEC",
    ]

    # ---- FastAPI 服务配置 ----
    host: str = "0.0.0.0"
    port: int = 8000
    public_url: str = ""  # 公网映射地址（用于飞书事件回调）

    @property
    def llm(self) -> LlmConfig:
        """延迟读取 LLM 配置"""
        return LlmConfig()

    @property
    def feishu(self) -> FeishuConfig:
        """延迟读取飞书配置"""
        return FeishuConfig()

    @property
    def mysql(self) -> MysqlConfig:
        """延迟读取 MySQL 配置"""
        return MysqlConfig()


# 全局单例实例（所有模块从此导入）
settings = Settings()
