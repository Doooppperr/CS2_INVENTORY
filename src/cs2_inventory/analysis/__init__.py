"""库存分析的公共入口。路由、权限、数据读取和存档分别维护。"""
from .archive import archive_private_snapshot, archive_snapshot
from .history import backfill_analysis, import_history
from .models import ensure_analysis_schema

__all__ = [
    "archive_private_snapshot", "archive_snapshot", "backfill_analysis", "ensure_analysis_schema",
    "import_history", "register_analysis",
]


def register_analysis(app):
    from .routes import analysis
    app.register_blueprint(analysis)
