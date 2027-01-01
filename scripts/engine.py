#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper6 L0 计算引擎（GitHub Actions 版）
顺序执行 scripts/plan.json 中的任务，一个算完自动接下一个；
scripts/state.json 记录进度，重启不重算；结果写 RESULTS/energies.csv。
预算由环境变量 MAX_MINUTES 控制（默认 330），超预算前不再起新任务。
"""
import json, os, re, shutil, subprocess, sys, time, datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(ROOT)
CFG = json.load(open(os.path.join(ROOT, "config.json")))
PLAN = json.load(open(os.path.join(ROOT, "plan.json")))
STATE_PATH = os.path.join(ROOT, "state.json")
RESULTS = os.path.join(BASE, "RESULTS")
CALC = os.path.join(BASE, "calc")
LOG = os.path.join(BASE, "engine.log")
os.makedirs(RESULTS, exist_ok=True)
os.makedirs(CALC, exist_ok=True)

PW_BIN = os.environ.get("PW_BIN") or CFG.get("pw_bin") or shutil.which("pw.x")
if not PW_BIN:
    for cand in (os.path.expanduser("~/qe/build/bin/pw.x"),):
        if os.path.exists(cand):
            PW_BIN = cand
            break
PSEUDO_DIR = CFG.get("pseudo_dir") or os.path.join(BASE, "pp")
LIBDIR = CFG.get("libdir") or ""
if not os.path.isabs(PSEUDO_DIR):
    PSEUDO_DIR = os.path.abspath(os.path.join(BASE, PSEUDO_DIR))


def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_state():
    if os.path.exists(STATE_PATH):
        return json.load(open(STATE_PATH))
    return {"done": {}, "failed": {}, "chunks": {}, "started_at": datetime.datetime.now().isoformat()}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def bcc_supercell(a, n, comp=None, dims=None):
    """bcc 超胞（dims=(nx,ny,nz)，默认 n*n*n）。
    comp=None 时返回纯元素位置；给定 comp（如 {"V":8,"Ti":8}）时按两个子晶格
    （顶角 A / 体心 B）分配元素，得到有序近似（B2 型），不是随机构型（非 SQS）。
    该近似的局限在输出里用 ordered_approx 标记，正文需说明未做构型平均。"""
    nx, ny, nz = dims if dims else (n, n, n)
    cell = [[a * nx, 0, 0], [0, a * ny, 0], [0, 0, a * nz]]
    posA, posB = [], []
    for i in range(nx):
        for j in range(ny):
            for k in range(nz):
                posA.append((i / nx, j / ny, k / nz))
                posB.append(((i + 0.5) / nx, (j + 0.5) / ny, (k + 0.5) / nz))
    pos = posA + posB
    if not comp:
        return cell, pos, None

    # 两子晶格各占一半：元素按计数依次铺，保证总数与 comp 一致
    host_species = []
    for sub, nsub in ((posA, len(posA)), (posB, len(posB))):
        left = {el: cnt / 2.0 for el, cnt in comp.items()}
        filled = []
        for el in sorted(comp):
            k_take = int(round(left[el]))
            filled.extend([el] * k_take)
        # 补齐/截断到子晶格原子数
        while len(filled) < nsub:
            filled.append(sorted(comp)[0])
        filled = filled[:nsub]
        host_species.extend(filled)
    return cell, pos, host_species


def interstitial(kind, n):
    """间隙位坐标：先按常规 bcc 立方轴（单位 a）给出，再除以 n 转成分数坐标。
    注意：bcc 的八面体位于面心 (0.5,0,0)a；四面体位于 (0.25,0.25,0.25)a。
    早期版本把超胞分数坐标当成常规晶格坐标直接填 (0.25,0.25,0.25)，
    在 n=2 时正好落在体心原子位，pw.x 会报 atoms overlap —— 已修正。"""
    if kind == "O":
        return (0.5 / n, 0.0, 0.0)
    if kind == "T":
        # bcc 四面体：常规胞 (1/2,1/4,0)，4 个最近邻，距离 0.559a。
        # 旧版写 (0.25,0.25,0.25) 是 fcc 的 T 位；在 bcc 中该点落在
        # <111> 最近邻键中点（2 配位、0.433a），H-M 仅 1.31-1.43 A，
        # 属结构性错误（2026-12-09 修正，旧 T 结果作废）。
        return (0.5 / n, 0.25 / n, 0.0)
    raise ValueError(kind)


def est_mem_gb(nat, ecut, nks):
    v_bohr = 14.0 * nat * 6.748
    npw = v_bohr * (ecut ** 1.5) / (6 * 3.14159 ** 2)
    nband = int(nat * 7) + 10
    wfc = npw * nband * 16 / 1e9
    grids = 4 * npw * 16 / 1e9
    return wfc * nks * 2.2 + grids


def make_input(task, restart=False):
    el = task["element"]
    ecut = task["ecut"]
    ecutrho = ecut * CFG["dual"]
    degauss = task.get("degauss", CFG["degauss"])
    if task.get("kind") == "h2":
        box = task.get("box", 15.0)
        bond = task.get("bond", 0.74)
        cell = [[box, 0, 0], [0, box, 0], [0, 0, box]]
        pos = [(0.5, 0.5, 0.5), (0.5, 0.5, 0.5 + bond / box)]
        species = ["H", "H"]
    elif task.get("structure") == "hcp":
        a = task.get("a0") or 2.95
        c = task.get("c") or a * (task.get("c_over_a") or 1.588)
        cell = [[a, 0, 0], [-a / 2, a * (3 ** 0.5) / 2, 0], [0, 0, c]]
        pos = [(0, 0, 0), (1.0 / 3, 2.0 / 3, 0.5)]
        species = [el, el]
        nat_h = len(pos)
    else:
        n = task["n"]
        a0 = task.get("a0") or CFG["a0"][el]
        a0 = a0 * task.get("strain", 1.0)
        cell, host, host_species = bcc_supercell(a0, n, task.get("comp"), dims=task.get("dims"))
        if task.get("arrangement"):          # L2 构型采样：显式给出 16 个位点的元素
            arr = list(task["arrangement"])
            if len(arr) != len(host):
                raise RuntimeError(f"{task['tag']}: arrangement 长度 {len(arr)} != 宿主 {len(host)}")
            host_species = arr
            uniq = {e: arr.count(e) for e in set(arr)}
            for e, c in task.get("comp", {}).items():
                if uniq.get(e, 0) != c:
                    raise RuntimeError(f"{task['tag']}: 成分不符 {uniq} vs comp {task['comp']}")
        species = list(host_species) if host_species else [el] * len(host)
        pos = list(host)
        if task.get("site"):
            if task.get("h_frac") is not None:
                hf = task["h_frac"]
                if len(hf) != 3:
                    raise RuntimeError(f"{task['tag']}: h_frac 必须为 3 个分数坐标")
                site_frac = tuple(float(x) % 1.0 for x in hf)
            else:
                site_frac = interstitial(task["site"], n)
            A = cell[0][0]
            dmin = 1e9
            for hp in host:
                d2 = 0.0
                for k in range(3):
                    d = abs(site_frac[k] - hp[k])
                    d = min(d, 1.0 - d) * A
                    d2 += d * d
                dmin = min(dmin, d2 ** 0.5)
            if dmin < 0.9:
                raise RuntimeError(f"{task['tag']}: 间隙位与宿主原子重合 dmin={dmin:.3f} A")
            hd = task.get("h_disp", 0.0)
            if hd:
                hvec = hd if isinstance(hd, (list, tuple)) else (hd, 0.0, 0.0)
                site_frac = tuple(site_frac[k] + hvec[k] / cell[k][k] for k in range(3))
                dmin = 1e9
                for hp in host:
                    d2 = sum((min(abs(site_frac[k] - hp[k]), 1 - abs(site_frac[k] - hp[k])) * cell[k][k]) ** 2
                             for k in range(3))
                    dmin = min(dmin, d2 ** 0.5)
                if dmin < 0.9:
                    raise RuntimeError(f"{task['tag']}: H 位移后与宿主重合 dmin={dmin:.3f}")
            pos.append(site_frac)
            species.append("H")
    nat = len(pos)
    mem = est_mem_gb(nat, ecut, len(task["k"]))
    if mem > CFG["mem_limit_gb"]:
        raise RuntimeError(f"内存预估 {mem:.2f} GB > 上限 {CFG['mem_limit_gb']} GB")

    lines = ["&CONTROL",
             f"  calculation = '{task['calc']}'",
             f"  prefix = '{task['tag']}'",
             "  outdir = './tmp'",
             f"  pseudo_dir = '{PSEUDO_DIR}'",
             "  disk_io = 'now'",
             "  verbosity = 'high'",
             f"  restart_mode = '{'restart' if restart else 'from_scratch'}'",
             f"  forc_conv_thr = {CFG['forc_conv_thr']}",
             f"  etot_conv_thr = {CFG['etot_conv_thr']}"]
    if task["calc"] in ("relax", "vc-relax") and CFG.get("chunk_s"):
        lines.append(f"  max_seconds = {CFG['chunk_s']}")
    lines += ["/", "&SYSTEM", "  ibrav = 0", f"  nat = {nat}", f"  ntyp = {len(set(species))}",
              f"  ecutwfc = {ecut}", f"  ecutrho = {ecutrho}",
              "  occupations = 'smearing'", "  smearing = 'mv'", f"  degauss = {degauss}"]
    if task.get("nspin") == 2:
        lines += ["  nspin = 2"]
        for i, sp in enumerate(dict.fromkeys(species), start=1):
            lines.append(f"  starting_magnetization({i}) = {task.get('mag', 0.3)}")
    lines += ["/", "&ELECTRONS", f"  conv_thr = {task.get('conv', CFG['conv_thr'])}",
              f"  mixing_beta = {task.get('mixing', 0.3)}", "/"]
    if task["calc"] in ("relax", "vc-relax"):
        lines += ["&IONS", "  ion_dynamics = 'bfgs'", "/"]
    if task["calc"] == "vc-relax":
        lines += ["&CELL", "  cell_dynamics = 'bfgs'", "/"]
    lines.append("ATOMIC_SPECIES")
    for s in sorted(set(species)):
        ppname = (task.get("pp") or {}).get(s, CFG['pseudo'][s])
        lines.append(f"  {s} {CFG['mass'][s]} {ppname}")
    lines.append("CELL_PARAMETERS angstrom")
    for v in cell:
        lines.append("  {:12.8f} {:12.8f} {:12.8f}".format(*v))
    lines.append("ATOMIC_POSITIONS crystal")
    fix_host = bool(task.get("fix_host"))
    for s, p in zip(species, pos):
        if fix_host and s != "H":
            lines.append("  {:<3s} {:10.8f} {:10.8f} {:10.8f}  0 0 0".format(s, *p))
        elif fix_host:
            lines.append("  {:<3s} {:10.8f} {:10.8f} {:10.8f}  1 1 1".format(s, *p))
        else:
            lines.append("  {:<3s} {:10.8f} {:10.8f} {:10.8f}".format(s, *p))
    lines.append("K_POINTS automatic")
    lines.append("  {} {} {} 0 0 0".format(*task["k"]))
    return "\n".join(lines) + "\n", nat, mem


def parse_out(text):
    d = {}
    m = re.search(r"!    total energy              =\s+([-0-9.]+) Ry", text)
    if m:
        d["etot_ry"] = float(m.group(1))
        d["etot_ev"] = float(m.group(1)) * 13.6056980659
    m = re.search(r"convergence has been achieved in\s+([0-9]+) iterations", text)
    d["scf_iter"] = int(m.group(1)) if m else None
    d["job_done"] = "JOB DONE" in text
    d["relax_done"] = bool(re.search(r"bfgs converged|End of BFGS Geometry Optimization", text))
    d["time_cut"] = bool(re.search(r"Max(imum)? CPU time|max_seconds", text))
    m = re.search(r"total magnetization\s+=\s+([-0-9.]+)", text)
    if m:
        d["mag_total"] = float(m.group(1))
    m = re.search(r"Begin final coordinates.*?CELL_PARAMETERS \(angstrom\)\n((?:\s+[-0-9.]+\s+[-0-9.]+\s+[-0-9.]+\n){3})",
                  text, re.S)
    if m:
        cell = [[float(x) for x in ln.split()] for ln in m.group(1).strip().split("\n")]
        d["vol_ang3"] = abs(cell[0][0] * (cell[1][1] * cell[2][2] - cell[1][2] * cell[2][1])
                            - cell[0][1] * (cell[1][0] * cell[2][2] - cell[1][2] * cell[2][0])
                            + cell[0][2] * (cell[1][0] * cell[2][1] - cell[1][1] * cell[2][0]))
    return d


def append_csv(tag, task, d, wall):
    path = os.path.join(RESULTS, "energies.csv")
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write("tag,element,calc,site,n,ecut,k,ecutrho,etot_ry,etot_ev,scf_iter,job_done,mag_total,vol_ang3,wall_s,utc\n")
        f.write(",".join(str(x) for x in [
            tag, task["element"], task["calc"], task.get("site", "-"), task.get("n", 0),
            task["ecut"], "x".join(map(str, task["k"])), task["ecut"] * CFG["dual"],
            d.get("etot_ry", ""), d.get("etot_ev", ""), d.get("scf_iter", ""),
            d.get("job_done", ""), d.get("mag_total", ""), d.get("vol_ang3", ""),
            round(wall, 1), datetime.datetime.utcnow().isoformat(timespec="seconds")]) + "\n")


def run_task(tag, task, st):
    wdir = os.path.join(CALC, tag)
    os.makedirs(wdir, exist_ok=True)
    training = task["calc"] in ("relax", "vc-relax")
    n_chunk = st.setdefault("chunks", {}).get(tag, 0)
    restart = training and n_chunk > 0 and os.path.isdir(os.path.join(wdir, "tmp"))
    if training and not restart:
        shutil.rmtree(os.path.join(wdir, "tmp"), ignore_errors=True)
    inp, nat, mem = make_input(task, restart=restart)
    open(os.path.join(wdir, "pw.in"), "w").write(inp)
    log(f"START {tag} nat={nat} ecut={task['ecut']} k={task['k']} 片={n_chunk+1} restart={restart} mem~{mem:.2f}GB")
    t0 = time.time()
    env = dict(os.environ)
    env["OMP_NUM_THREADS"] = str(CFG["omp"])
    if LIBDIR:
        env["LD_LIBRARY_PATH"] = LIBDIR + ":" + env.get("LD_LIBRARY_PATH", "")
    st["chunks"][tag] = n_chunk + 1
    save_state(st)   # 先持久化分片计数：沙箱随时可能被回收，保证下次能 restart 续算
    of = os.path.join(wdir, f"out_{n_chunk+1}.txt")
    with open(of, "w") as fo:
        p = subprocess.run([PW_BIN, "-in", "pw.in"], cwd=wdir, env=env, stdout=fo, stderr=subprocess.STDOUT)
    wall = time.time() - t0
    # 留档：把 QE 的结构快照 data-file-schema.xml 复制到任务目录，避免 tmp 被清理后丢失最终结构/晶胞
    schema = os.path.join(wdir, "tmp", tag + ".save", "data-file-schema.xml")
    if os.path.exists(schema):
        try:
            shutil.copyfile(schema, os.path.join(wdir, "schema.xml"))
        except Exception:
            pass
    text = open(of, errors="ignore").read()
    d = parse_out(text)
    d["returncode"] = p.returncode
    if not training:
        shutil.rmtree(os.path.join(wdir, "tmp"), ignore_errors=True)
    append_csv(tag, task, d, wall)
    if training:
        st["chunks"][tag] = n_chunk + 1
        save_state(st)
        if d.get("relax_done"):
            log(f"DONE {tag} E={d.get('etot_ry')} Ry 共 {n_chunk+1} 片 wall={wall/60:.1f} min")
            return "done", d
        if d.get("time_cut") or p.returncode == 0:
            log(f"CHUNK {tag} 第 {n_chunk+1} 片 E={d.get('etot_ry')} wall={wall/60:.1f} min，待续")
            return "partial", d
    ok = d.get("job_done") and d.get("scf_iter")
    log(f"{'DONE' if ok else 'FAIL'} {tag} E={d.get('etot_ry')} Ry wall={wall/60:.1f} min rc={p.returncode}")
    return ("done" if ok else "fail"), d


def main():
    global PLAN
    budget = float(os.environ.get("MAX_MINUTES", 330)) * 60
    t_start = time.time()
    if not PW_BIN or not os.path.exists(PW_BIN):
        log(f"FATAL pw.x 找不到: {PW_BIN}")
        sys.exit(2)
    st = load_state()
    # 队列自动续料：待办不足时按既有维度补料（失败不阻断计算）
    try:
        import refill
        n_add = refill.maybe_refill(os.path.join(ROOT, "plan.json"),
                                    os.path.join(ROOT, "state.json"), log=log)
        if n_add:
            PLAN = json.load(open(os.path.join(ROOT, "plan.json")))
    except Exception as e:
        log(f"[refill] 跳过（{type(e).__name__}: {e}）")
    tasks = PLAN["tasks"]
    log(f"pw.x = {PW_BIN}; queue size={len(tasks)} done={len(st['done'])} budget={budget/60:.0f} min")
    max_passes = CFG.get("max_passes", 200)
    for p in range(max_passes):
        if time.time() - t_start > budget:
            log("预算用尽，停止起新任务")
            break
        progressed = False
        ordered = sorted(tasks, key=lambda t: (0 if st.get("chunks", {}).get(t["tag"], 0) > 0 else 1,
                                              -st.get("chunks", {}).get(t["tag"], 0)))
        for task in ordered:
            tag = task["tag"]
            if tag in st["done"]:
                continue
            if st["failed"].get(tag, 0) >= CFG.get("max_retry", 3):
                continue
            if time.time() - t_start > budget:
                break
            try:
                status, d = run_task(tag, task, st)
            except Exception as e:
                log(f"ERROR {tag}: {e}")
                st["failed"][tag] = st["failed"].get(tag, 0) + 1
                save_state(st)
                break
            if status == "done":
                st["done"][tag] = {"etot_ry": d.get("etot_ry"), "chunks": st.get("chunks", {}).get(tag, 0)}
                progressed = True
            elif status == "partial":
                progressed = True
            else:
                st["failed"][tag] = st["failed"].get(tag, 0) + 1
            save_state(st)
            # 深度优先：一轮只推一个任务，直到它 bfgs 收敛再换下一个，
            # 避免 18 个任务全停在半成品、云电脑停机时无一条完整结果可用。
            break
        if not progressed:
            log(f"第 {p+1} 轮无进展，退出")
            break
        left = [t for t in tasks if t["tag"] not in st["done"]
                and st["failed"].get(t["tag"], 0) < CFG.get("max_retry", 3)]
        if not left:
            break
    total = len(tasks)
    log(f"结束 —— 完成 {len(st['done'])}/{total}")
    # 预算/轮次到点属正常收工：未完成任务留待下一次 run；
    # 仅当存在真正失败（重试次数用尽）时才返回非零，便于把“真异常”与“没跑完”区分开。
    pending = [t for t in tasks if t["tag"] not in st["done"]]
    dead = [t["tag"] for t in pending if st["failed"].get(t["tag"], 0) >= CFG.get("max_retry", 3)]
    if dead:
        log(f"失败任务（重试用尽）{len(dead)} 项: {dead[:5]}")
        sys.exit(1)
    log("预算/轮次到点，正常返回 0")
    sys.exit(0 if len(st["done"]) == total else 0)


if __name__ == "__main__":
    main()
