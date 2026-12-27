"""复核指定库存副本中的公开物品和黄锁交集。只读本地 SQLite，不联网。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Aggregate:
    # 数据来源、筛选规则和生产字段见 开发文档/黄锁自研.md。
    selected_snapshots: int = 95
    incomplete_public: int = 40
    paired_snapshots: int = 55
    paired_targets: int = 23
    supplier_positive_snapshots: int = 40
    supplier_positive_targets: int = 21
    supplier_asset_observations: int = 2193
    public_observations_when_positive: int = 5998
    public_observations_all: int = 7008
    both_memberships: int = 0
    positive_public_count_gaps: int = 55
    exact_public_count_gaps: int = 0
    time_delta_median_seconds: float = 11.93
    time_delta_max_seconds: float = 60.36


def compute(data: Aggregate) -> dict:
    """输入是已经按来源成员核对过的汇总，无法由此还原逐条标签或逐轮数据。"""
    selected = data.selected_snapshots
    pairs, positive = data.paired_snapshots, data.supplier_positive_snapshots
    protected, public = (
        data.supplier_asset_observations,
        data.public_observations_when_positive,
    )
    common = data.both_memberships
    if not (
        all(
            type(v) is int and v >= 0
            for k, v in asdict(data).items()
            if not k.endswith("seconds")
        )
        and selected == pairs + data.incomplete_public
        and 0 < data.supplier_positive_targets <= positive <= pairs
        and data.supplier_positive_targets <= data.paired_targets <= pairs
        and positive <= protected
        and public <= data.public_observations_all
        and common <= min(protected, public)
        and data.positive_public_count_gaps == pairs
        and data.exact_public_count_gaps <= pairs
        and 0 <= data.time_delta_median_seconds <= data.time_delta_max_seconds
    ):
        raise ValueError("汇总口径不一致，不能套用本轮公式")
    return {
        "source": "frozen_example_2026_12_28",
        "input": asdict(data),
        "usable_snapshot_fraction": pairs / selected,
        "supplier_positive_snapshot_fraction": positive / pairs,
        "supplier_empty_snapshots": pairs - positive,
        "public_observations_when_supplier_empty": data.public_observations_all
        - public,
        "recorded_id_overlap_fraction_of_supplier": common / protected,
        "supplier_observations_without_public_id_match": protected - common,
        "union_id_observations_when_supplier_positive": public + protected - common,
        "count_gap_positive_but_supplier_empty": pairs - positive,
        "count_gap_equals_supplier_fraction": data.exact_public_count_gaps / pairs,
        "independent_accuracy": None,
        "independent_recall": None,
        "account_protected_total": None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--database", type=Path, help="已获授权的库存数据库副本路径")
    group.add_argument(
        "--example", action="store_true", help="仅用 2026-12-28 的固定汇总值演示公式"
    )
    args = parser.parse_args()
    if args.example:
        result = compute(Aggregate())
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from cs2_inventory.research.retained import retained_summary

        result = retained_summary(args.database)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
