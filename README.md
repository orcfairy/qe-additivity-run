# qe-additivity-run

paper6（"二元合金氢溶解焓可加性残差"）L0 前置层的最小算例执行仓库。

- 公开仓库只跑**方法层**算例（纯金属体相与 H2 参考分子），不含任何含氢固溶体结果。
- 计算在 GitHub Actions 的 `ubuntu-latest` runner 上跑，QE 由 conda-forge `qe=7.2` 提供。
- 赝势在运行时从 Materials Cloud SSSP 1.2.1 (PBE efficiency) 下载，并用 MD5 逐字节锁定版本
  （必须与云电脑上产生基准数据的同一份一致，否则脚本报错退出）。
- 结果通过 `actions/upload-artifact` 回传，保留 30 天；不向仓库提交结果。
