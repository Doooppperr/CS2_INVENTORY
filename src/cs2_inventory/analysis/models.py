"""每仓每天只保留一份持仓汇总。逐轮变更独立于短期原始快照。"""
from ..database import db


class AnalysisDay(db.Model):
    __tablename__ = "analysis_days"
    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True)
    day = db.Column(db.String(10), primary_key=True)
    private = db.Column(db.Boolean, primary_key=True)
    scanned_at = db.Column(db.DateTime, nullable=False)
    holdings = db.Column(db.LargeBinary, nullable=False)
    events = db.Column(db.LargeBinary, nullable=False)
    compared = db.Column(db.Boolean, nullable=False)
    __table_args__ = (db.Index("ix_analysis_period", "private", "day", "target_id"),)


class AnalysisCursor(db.Model):
    """每个仓库只保留最新一轮资产身份，用来识别下次变动和转可交易。"""

    __tablename__ = "analysis_cursors"
    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True)
    stream = db.Column(db.String(12), primary_key=True)
    scanned_at = db.Column(db.DateTime, nullable=False)
    policy = db.Column(db.String(40), nullable=False)
    assets = db.Column(db.LargeBinary, nullable=False)


def ensure_analysis_schema():
    """部署和旧库升级入口，新建测试库由 db.create_all 一并建立。"""
    db.metadata.create_all(db.engine, tables=[AnalysisDay.__table__, AnalysisCursor.__table__])
