# 河狸工坊 0.2.0-dev.9 双端隔离候选源码

本标签包含普通版程序源码和安装器，测试资料不随标签发布。安装、回退和诊断见 kit/先读我.txt。禁止把本候选直接覆盖到正式版。发行签名、公证以及真实桌面和原聊天表现分别验收。

## 构建

下载本标签的源码后，在源码根运行 `shasum -a 256 -c source.sha256`。需要 Apple 芯片 Mac、Swift 6.4、Python 3.12 及 Node。work/ui.py 为两张页面的生成入口。可在全新本机工作副本中执行以下操作。

```sh
python3.12 -IB work/ui.py
python3.12 -IB work/assemble.py "$OUT" "$MAC_RESOURCES" "$WINDOWS_ROOT" "$DOTNET_ROOT" "$PACKAGES" "$NET48"
```

- OUT 是不存在的本机输出目录。MAC_RESOURCES 为已核正式版 0.1.18 的河狸工坊.app/Contents/Resources，WINDOWS_ROOT 为同版 BeaverWorkshop。按 src 中两端的依赖清单逐件校验，仅取运行库和图标。
- DOTNET_ROOT 为 Mac 版 .NET SDK 10.0.405 目录，PACKAGES 为微软官方 NuGet 离线缓存，含 .NET 10.0.16 的 win-x64 宿主包、运行库、WindowsDesktop 参考库及 Microsoft.Web.WebView2 1.0.2903.40。在本机 APFS 同卷复制缓存后离线编译，不改原件。win/Beaver.csproj 是主程序交叉构建项目。
- NET48 为 NuGet 官方 Microsoft.NETFramework.ReferenceAssemblies.net48 1.0.3 nupkg 文件，仅取六个参考程序集元数据编译两只 Windows 辅助程序。按 NuGet 官方目录 SHA-512 逐字校验。该包不随源码或成品分发，授权见 https://github.com/Microsoft/dotnet/blob/master/LICENSE 。此次离线环境的包签名时间戳链未通过本机信任验证，未调整信任设置。另有 Windows 本机编译路线 work/send.py 和 win/build.ps1，需对应工具，不能将两种构建结果混用。
- 两端共享 src/v3/shared、src/源码/core 和两张页面，原聊天入口在 native_bridge.py、codex_native.py、bot_actions.py。桌面适配见 src/源码/Mac 和 Windows。工具、附件、辅助服务和模型调用按实际权限开放。此包不含用户登录、私有资料或任何真实调用权限。
- 重新构建的二进制文件须独立验包。Mac 本地签名与 Windows 二进制结构无误均不代表实际安装、界面、第三方接入或正式发布通过。

