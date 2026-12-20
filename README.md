<p align="center">
<picture>
  <source media="(max-width: 760px)" srcset="docs/home/brand-narrow.png">
  <img src="docs/home/brand-wide.png" width="100%" alt="河狸工坊 · 把常用的 AI 组起来，分头干活，互相审稿。">
</picture>
</p>

<p align="center">
  <a href="https://beava.pages.dev/download/workshop/v0.1.17/mac"><img src="docs/home/mac.png" height="40" alt="下载 Mac 版 0.1.17"></a>&nbsp;&nbsp;
  <a href="https://beava.pages.dev/download/workshop/v0.1.17/windows"><img src="docs/home/windows.png" height="40" alt="下载 Windows 版 0.1.17"></a>
</p>

<p align="center"><sub>上方按钮提供中文文件名　·　<a href="https://beava.pages.dev/SHA256-v0.1.17-v1.1.3.txt">核对文件</a>　·　GitHub 备用下载（英文文件名）　<a href="https://github.com/chuanwan50-hue/beaver-workshop/releases/download/v0.1.17/Beaver-Workshop-0.1.17-Mac.zip">Mac</a>　·　<a href="https://github.com/chuanwan50-hue/beaver-workshop/releases/download/v0.1.17/Beaver-Workshop-0.1.17-Windows-x64.zip">Windows</a></sub></p>

<p align="center">Mac · Windows 0.1.17　·　<a href="https://github.com/chuanwan50-hue/beaver-workshop/releases/tag/v0.1.17">版本说明和校验值</a>　·　<a href="GUIDE.md">使用指南</a>　·　<a href="BUILD.md">源码构建</a></p>

## 让几个 AI 在同一个聊天里分工

在河狸工坊里选好主导、执行和评审，确认允许发给谁、能发哪些内容。完成客户端接入后，你可以在原聊天里交代需求，看主导怎么分工，再追问帮手交回的原文。

例如，你让帮手核对书市海报，主导负责检查有没有把“预计开幕”写成“保证开幕”。需要修改时，主导可以把原单退给原人补一次。没有授权的材料留在原聊天里。

![工坊概览，示例分工](docs/overview.png)

## 第一次使用

- **Mac** 适用 Apple 芯片和 macOS 14 以上。完整解压后将应用放入自己的“应用程序”文件夹。应用仅本机签名，未公证。首次遇到系统拦截，先看[安装、校验和单独授权步骤](GUIDE.md)。可先点概览中的“原聊天离线实操”，用模拟角色体验派单、核对和查原答。
- **Windows** 适用 Windows 10 / 11 x64，需 WebView2。完整解压到独立目录，打开 BeaverWorkshop.exe。已交叉编译并完成离线逻辑自检，尚未通过 Windows 真机验收。可先运行“Windows本机自检.cmd”。
- **从旧版升级** 请先退出并备份旧程序和数据。若原程序旁有“工坊数据”，在原位置更新程序并保留该文件夹。不要直接覆盖整个文件夹。升级后核对接入和授权。需要继续使用上版流程时，可从[历史版本](https://github.com/chuanwan50-hue/beaver-workshop/releases/tag/v0.1.14)下载。

## 0.1.17 更新

新装时数据保存在当前用户目录，原地升级优先沿用应用旁的旧数据。改进本机入口识别，处理历史记录异常，解决首启读写失败时显示“本地回执编号不匹配”的问题。

## 0.1.15 新增 Bot 讨论

- Codex 和 Claude Code 可分别在已登记的原聊天里带队，无需来回切换全局主导。
- 在原聊天说“打开河狸工坊 Bot”，按聊天短码勾选搭档。鼠标移到侧栏双河狸上看摘要，点击固定。按需、点名、全员都只在该聊天的名单里选人。
- 可在原聊天追问原答。说“关闭河狸工坊 Bot”后，下一轮恢复普通分工。选人不发消息，实际请求按你登记的渠道和授权执行。
- 两端已做模拟聊天和本机回环验证。真实客户端能否使用，取决于接入配置和能否提供当前会话证据。

## 其他功能

- 在成员管理里查询兼容服务的型号、选择帮手来源、查看接口余量。启用渠道后仍须采用分工并登记原聊天。
- 原聊天支持 OpenCode 插件，另提供 [Codex、CodeBuddy、千问和 Claude Code 接入说明](docs/多端接入.md)。四个新适配器通过了模拟协议测试，实际可用性取决于客户端提供的会话信息。反重力目前可识别和配置成员。
- 跨轮评审核对原稿和作者，长任务按进展延长等待。视频支持兼容接口，按单批准后回原聊天取片。
- 搭配[河狸手册](https://github.com/chuanwan50-hue/beaver-handbook)分享版可用通用八节，工坊也可单独使用。

真实接口可能产生费用，请先看清预览中的权限、次数和期限。需要严格审核的内容建议保留本人最终确认。

项目暂未指定开源许可证。随包第三方组件保留各自的许可与声明。
