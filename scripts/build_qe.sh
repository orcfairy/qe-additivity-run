#!/usr/bin/env bash
# 编译 Quantum ESPRESSO 7.2（只建 pw.x），串行 + 系统 openblas/fftw3
# 失败时用 ::error:: 把日志关键行写进 GitHub 的公开 annotation，便于无登录排查
set -uo pipefail
QE_ROOT="${QE_ROOT:-$HOME/qe}"
QE_ROOT="${QE_ROOT%/}"
VER="qe-7.2"

annot() { local tag="$1" f="$2"; while IFS= read -r line; do echo "::error title=${tag}::${line}"; done < <(tail -6 "$f"); }

if [ -x "$QE_ROOT/build/bin/pw.x" ]; then
  echo "cache hit"
  exit 0
fi
rm -rf "$QE_ROOT"
if ! git clone --depth 1 --branch "$VER" https://github.com/QEF/q-e.git "$QE_ROOT" > clone.log 2>&1; then
  annot "clone" clone.log; echo "::error title=clone::failed"; exit 1
fi
cd "$QE_ROOT"
if ! ./configure --disable-parallel --enable-openmp=no > configure.log 2>&1; then
  annot "configure" configure.log; exit 1
fi
if ! make -j"$(nproc)" > make.log 2>&1; then
  annot "make" make.log; tail -30 make.log; exit 1
fi
PWX="$(find "$QE_ROOT" -maxdepth 3 -name pw.x -type f | head -1)"
if [ -z "$PWX" ]; then
  echo "::error title=build::no pw.x anywhere under QE_ROOT"
  tail -10 make.log
  ls -l "$QE_ROOT/bin" 2>&1 | head -10
  exit 1
fi
chmod +x "$PWX"
echo "PWX=$PWX"
echo "built ok: $(du -sh "$QE_ROOT" | cut -f1)"
