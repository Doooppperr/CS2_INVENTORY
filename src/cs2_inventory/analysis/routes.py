"""分析 API 均为只读。界面取数不写快照、不发起扫描。"""
from flask import Blueprint, jsonify, request

from ..auth import login_required
from .access import number, select_targets

analysis = Blueprint("analysis", __name__, url_prefix="/api/analysis")


@analysis.get("/<view>")
@login_required
def report(user, view):
    from .reports import REPORTS, build_report

    if view not in REPORTS:
        return jsonify(error="分析页面不存在"), 404
    try:
        args = request.args
        selection = select_targets(user, args)
        if view == "warehouse":
            target_id = number(args, "target_id")
            if target_id not in selection.targets:
                raise LookupError("找不到该仓库")
            selection.targets = {target_id: selection.targets[target_id]}
        return jsonify(build_report(selection, view, args))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except PermissionError as exc:
        return jsonify(error=str(exc)), 403
    except LookupError as exc:
        return jsonify(error=str(exc)), 404
