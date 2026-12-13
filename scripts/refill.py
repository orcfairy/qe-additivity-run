#!/usr/bin/env python3
"""refill.py — 队列自动续料（"不要算完，一直算下去"）。

规则：
  * 只在待办数 < FLOOR 时补料，每次补一批；
  * 只在既有物理维度内扩展（同一体系、同原型、已核实参数），不引入未验证元素；
  * plan 总量封顶 CAP，避免无限膨胀撑爆仓库与 RESULTS；
  * 生成的 tag 保证唯一、可复现（随机排布以 tag 为种子）。

调用：engine.py 启动时 try: refill.maybe_refill() —— 失败只记日志，不阻断计算。
"""
import json
import random
import hashlib
import os

FLOOR = 40       # 待办低于此值就补
BATCH = 40       # 每次补多少
CAP = 420        # plan 总任务上限

# 只扩这三对已闭环验证的合金（同 bcc 原型、有实验锚、构型采样已跑过）
PAIRS = [
    ("V8Ti8", "V", "Ti", 3.17),
    ("V8Nb8", "V", "Nb", 3.19),
    ("Ti8Nb8", "Ti", "Nb", 3.30),
]
SITES = ["O", "T"]


def _arr(tag, a, b):
    """以 tag 为种子生成 16 位点排布（8:8），可复现。"""
    seed = int(hashlib.md5(tag.encode()).hexdigest()[:8], 16)
    rnd = random.Random(seed)
    cells = [a] * 8 + [b] * 8
    rnd.shuffle(cells)
    return cells


def candidates(existing):
    """按维度轮转产出候选任务：构型采样 -> k=3 精度 -> ecut=70 精度。"""
    out = []
    for name, a, b, a0 in PAIRS:
        for site in SITES:
            for variant, extra in (
                ("cfg", {}),
                ("k3", {"k": [3, 3, 3]}),
                ("e70", {"ecut": 70}),
            ):
                for i in range(4):
                    tag = f"cfg_{name}_{site}_{variant}{i}"
                    if tag in existing:
                        continue
                    t = {
                        "tag": tag,
                        "element": a,
                        "n": 2,
                        "site": site,
                        "calc": "relax",
                        "ecut": 50,
                        "k": [2, 2, 2],
                        "a0": a0,
                        "comp": {a: 8, b: 8},
                        "arrangement": _arr(tag, a, b),
                        "_why": f"自动续料：{name} {site} 位构型采样（{variant}）",
                        "_fam": "cfg_auto",
                    }
                    t.update(extra)
                    out.append(t)
    return out


def maybe_refill(plan_path="scripts/plan.json", state_path="scripts/state.json", log=print):
    plan = json.load(open(plan_path))
    tasks = plan["tasks"]
    done = set(json.load(open(state_path))["done"])
    todo = [t for t in tasks if t["tag"] not in done]
    if len(todo) >= FLOOR:
        return 0
    if len(tasks) >= CAP:
        log(f"[refill] plan 已达上限 {CAP}，停止补料（待办 {len(todo)}）")
        return 0
    have = {t["tag"] for t in tasks}
    added = 0
    for t in candidates(have):
        if len(tasks) >= CAP or added >= BATCH:
            break
        tasks.append(t)
        have.add(t["tag"])
        added += 1
    if added:
        json.dump(plan, open(plan_path, "w"), ensure_ascii=False, indent=1)
        log(f"[refill] 补入 {added} 项，plan 总数 {len(tasks)}，待办 {len(todo) + added}")
    return added


if __name__ == "__main__":
    maybe_refill(log=lambda s: print(s, flush=True))
