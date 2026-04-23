"""
SQL 查询缓存机制

功能：
- 缓存 SQL 查询结果
- 相同 SQL 直接返回缓存
- 支持 TTL 过期时间
"""

import hashlib
import json
import time
from typing import Any, Dict, Optional

class SQLCache:
    """SQL 查询结果缓存"""
    
    def __init__(self, ttl: int = 300):
        """
        Args:
            ttl: 缓存过期时间（秒），默认 5 分钟
        """
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._ttl = ttl
    
    def _generate_key(self, sql: str, params: Optional[Dict] = None) -> str:
        """生成缓存键"""
        key_str = f"{sql}:{json.dumps(params or {}, sort_keys=True)}"
        return hashlib.md5(key_str.encode()).hexdigest()
    
    def get(self, sql: str, params: Optional[Dict] = None) -> Optional[Any]:
        """从缓存获取结果"""
        key = self._generate_key(sql, params)
        
        if key not in self._cache:
            return None
        
        cache_entry = self._cache[key]
        if time.time() - cache_entry["timestamp"] > self._ttl:
            # 过期，删除
            del self._cache[key]
            return None
        
        return cache_entry["data"]
    
    def set(self, sql: str, data: Any, params: Optional[Dict] = None):
        """缓存查询结果"""
        key = self._generate_key(sql, params)
        self._cache[key] = {
            "data": data,
            "timestamp": time.time()
        }
    
    def clear(self):
        """清空缓存"""
        self._cache.clear()
    
    def size(self) -> int:
        """返回缓存条目数"""
        return len(self._cache)

# 全局缓存实例
sql_cache = SQLCache(ttl=300)  # 5 分钟过期
