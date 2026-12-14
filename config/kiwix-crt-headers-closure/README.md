# CRT 与头文件共用源码

本目录保存两个已使用原生包的精确配方、原始包元数据和原许可。`mapping.json` 以相对路径连接同级上方的完整 Winpthreads 源包，其内含已验证的 MinGW-w64 裸 Git 仓库。两份配方分别匹配各自已验签二进制的 `.BUILDINFO` 校验值，均只声明同一固定 Git 提交作为源码输入。

## 源码定位

保留 `mapping.json` 中 `source_bodies[0].archive_relative_path` 指向的完整源包及其签名。源包内的裸仓库位于 `mingw-w64-winpthreads/mingw-w64`。固定提交为 `e3d18511f9759d455cae20c34703eea4a0723cf3`，tree 为 `0954b57774bff5dc6b3491d25d82b510d2590986`。保留对象、标签和其他 Git 元数据，配方的 `pkgver()` 使用 `git describe`。

## 离线开发重建

在已备齐相应工具与依赖的 MSYS2 UCRT64 开发环境中，把本目录和共用源包复制到独立工作目录。解开共用源包，把 `SRCDEST` 指向其 `mingw-w64-winpthreads` 目录，此目录的直接子目录 `mingw-w64` 就是配方声明的源别名。分别在新的包工作目录放入对应的原始 `PKGBUILD`，以 UCRT64 目标环境运行 `makepkg --holdver`，保持现有本地固定源。

原始 `build()`、`package()` 和 `pkgver()` 函数完整保存在各 `PKGBUILD`，并逐字转录于映射文件。原包的工具版本、buildenv、options 和 installed 记录保存在各 `.BUILDINFO`。原始构建进程展开后的 CFLAGS、CXXFLAGS、LDFLAGS 并未由上游 BUILDINFO 记录，映射文件保留此证据边界。

## 许可与发布绑定

CRT 包声明 ZPL-2.1。头文件包声明 ZPL-2.1 与 LGPL-2.1-or-later。各包的完整 COPYING、MinGW-w64 总说明和 runtime 版权声明按原字节保存，头文件另保留 DDK readme。按文件标明的 Public Domain、BSD、LGPL 等条款和原通知使用。

发布者需要把两个包记录与实际静态 CRT 启动对象、编译头文件证据相连。即使最终递归 DLL 集合没有 Winpthreads DLL，仍须供应映射引用的共用完整源码包。原包签名认证共用源包，两份独立配方通过各自已验签二进制的 BUILDINFO 摘要绑定。
