"""输入一个公开 SteamID64，检查普通访客实际收到的 CS2 黄锁标记。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cs2_inventory.research.public import query_public


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    include_items = "--items" in args
    if include_items:
        args = list(args)
        args.remove("--items")
    if len(args) != 1 or args[0] in {"--help", "-h"}:
        print("用法：python -I -B scripts/research_yellow_lock.py STEAMID64 [--items]")
        print("--items 列出本次公开响应中带黄锁标记的资产编号、物品名和数量。")
        print("仅限获准的公开访问。0 表示见到黄锁，3 表示本次未见，2 表示查询失败。")
        return 0 if args in (["--help"], ["-h"]) else 2
    result = query_public(args[0])
    data = result.summary()
    if include_items and result.view is not None:
        data["visible_protected_items"] = [
            {"assetid": item.assetid, "name": item.market_name, "amount": item.amount}
            for item in result.view.protected
        ]
    print(json.dumps(data, indent=2, ensure_ascii=False))
    if result.view is None:
        return 2
    return 0 if result.view.protected else 3


if __name__ == "__main__":
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
