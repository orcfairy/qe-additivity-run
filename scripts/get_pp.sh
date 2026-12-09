#!/usr/bin/env bash
# 从 Materials Cloud SSSP 1.2.1 (PBE efficiency) 下载赝势包，抽出本队列需要的 4 个 UPF
# 并用 MD5 锁定版本：必须与云电脑上产生基准数据的那一份逐字节一致，否则拒绝继续。
set -euo pipefail
URL="https://archive.materialscloud.org/api/records/rcyfm-68h65/files/SSSP_1.2.1_PBE_efficiency.tar.gz/content"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$ROOT/pp"

TP=/tmp/sssp.tgz
for i in 1 2 3; do
  if curl -fL --retry 3 --retry-delay 5 --connect-timeout 30 -C - -o "$TP" "$URL"; then break; fi
  echo "download retry $i"; sleep 5
done
tar xzf "$TP" -C /tmp

for f in v_pbe_v1.4.uspp.F.UPF ti_pbe_v1.4.uspp.F.UPF Nb.pbe-spn-kjpaw_psl.0.3.0.UPF H.pbe-rrkjus_psl.1.0.0.UPF Zr_pbe_v1.uspp.F.UPF Ta_pbe_v1.uspp.F.UPF; do
  src="$(find /tmp -maxdepth 2 -name "$f" | head -1)"
  [ -n "$src" ] || { echo "MISSING $f in SSSP archive"; exit 1; }
  cp "$src" "$ROOT/pp/$f"
done

cat > "$ROOT/pp/MD5SUMS" <<'EOF'
22b79981416ebb76fdaf5b1b8640f6fb  v_pbe_v1.4.uspp.F.UPF
88a00a6731bd790ddea75d31a80cb452  ti_pbe_v1.4.uspp.F.UPF
411d72ad547312f8017e2943ceca08cc  Nb.pbe-spn-kjpaw_psl.0.3.0.UPF
f52b6d4d1c606e5624b1dc7b2218f220  H.pbe-rrkjus_psl.1.0.0.UPF
5db81b1e868ab7776c4564c113de050b  Zr_pbe_v1.uspp.F.UPF
f8bbe9446314a3b8ea5d9f3e3836c939  Ta_pbe_v1.uspp.F.UPF
EOF
# 第二组：GBRV PBEsol 与 Nb-USPP（泛函/赝势家族交叉验证）
GB="https://www.physics.rutgers.edu/gbrv"
for f in v_pbesol_v1.4.uspp.F.UPF ti_pbesol_v1.4.uspp.F.UPF h_pbesol_v1.4.uspp.F.UPF nb_pbesol_v1.uspp.F.UPF nb_pbe_v1.uspp.F.UPF; do
  curl -fL --retry 3 --connect-timeout 30 -o "$ROOT/pp/$f" "$GB/$f" || { echo "MISSING $f"; exit 1; }
done
cat >> "$ROOT/pp/MD5SUMS" <<'EOF2'
681edcf157a34edce6362944b47969ab  v_pbesol_v1.4.uspp.F.UPF
531645e322d654b80ea37800a7b4dc0d  ti_pbesol_v1.4.uspp.F.UPF
ff26bc21b6066a3eda418b480c2a5ec0  h_pbesol_v1.4.uspp.F.UPF
cc75c0469d1a0058e680afa1ffec7b3d  nb_pbesol_v1.uspp.F.UPF
f07a8fa7c1049ef141ee5d23e212814b  nb_pbe_v1.uspp.F.UPF
EOF2
cd "$ROOT/pp" && md5sum -c MD5SUMS
