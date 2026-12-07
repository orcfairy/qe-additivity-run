#!/usr/bin/env bash
# 编译 Quantum ESPRESSO 7.2（只要 pw.x），串行 + 系统 openblas/fftw3
# 命中缓存时（$HOME/qe 已存在且 pw.x 可执行）直接跳过，几十秒完成
set -euo pipefail
QE_ROOT="${QE_ROOT:-$HOME/qe}"
VER="qe-7.2"
if [ -x "$QE_ROOT/build/bin/pw.x" ]; then
  echo "cache hit: $("$QE_ROOT"/build/bin/pw.x -h 2>&1 | grep -m1 'Program PWSCF')"
  exit 0
fi
rm -rf "$QE_ROOT"
git clone --depth 1 --branch "$VER" https://github.com/QEF/q-e.git "$QE_ROOT"
cd "$QE_ROOT"
./configure --disable-parallel --enable-openmp=no > configure.log 2>&1 || { tail -40 configure.log; exit 1; }
make -j"$(nproc)" pw > make.log 2>&1 || { tail -60 make.log; exit 1; }
test -x build/bin/pw.x
echo "built: $(du -sh "$QE_ROOT" | cut -f1)"
