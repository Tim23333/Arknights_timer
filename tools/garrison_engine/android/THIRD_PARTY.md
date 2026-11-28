# 设备端第三方组件

微风的工具包会在需要时把下列静态二进制推送到设备私有目录
`/data/local/.timeline-garrison/`（root 下可执行），用户无需自行安装。
它们只用于卫戍实时协议采集（被动读取少量 TCP 流量），不会被加入系统分区。

## tcpdump 4.99.5 / libpcap 1.10.5

- 产物：`bin/tcpdump-arm64`、`bin/tcpdump-x86_64`（ELF64 静态，musl，由 ziglang 交叉编译）
- 来源：<https://www.tcpdump.org/release/tcpdump-4.99.5.tar.gz>、
  <https://www.tcpdump.org/release/libpcap-1.10.5.tar.gz>
- 构建：`tools/garrison_engine/android/build_tcpdump.md` 记录交叉编译步骤；
  构建时关闭 bluetooth/dbus/netmap/dpdk/rdma/libcap-ng 等非必要特性
- 许可证：BSD-3-Clause（tcpdump）与 BSD-3-Clause（libpcap）
  - tcpdump：`Copyright (c) 1988-2010 The TCPDUMP project`，全文见其源码 `LICENSE`
  - libpcap：`Copyright (c) 1988-2010 The TCPDUMP project`，全文见其源码 `LICENSE`
  - 完整文本随发布包附带；再分发时请保留本文件与原始许可证声明

## private_sniff（内置抓包器，B 方案）

- 产物：`bin/private-sniff-arm64`、`bin/private-sniff-x86_64`
- 源码：仓库内 `private_sniff.c`，随仓库许可证发布，不含第三方代码
