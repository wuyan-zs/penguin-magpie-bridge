# Penguin Go → Magpie 轻量桥接

Windows 单文件工具，把 Penguin Go MMSP 接口转换成 Magpie 可用的 OpenAI Chat Completions 服务。界面使用系统浏览器显示，关闭页面后程序保留在系统托盘。

[下载 Windows x64 单文件版](https://github.com/wuyan-zs/penguin-magpie-bridge/releases/latest) · [MIT 许可证](LICENSE)

## 使用

从发布页下载 `PenguinGo-Magpie-2.2.5-portable.exe`，放进可写的文件夹，双击即可打开本地管理页。账号和密钥会由 Windows DPAPI 加密，自动保存在 EXE 同目录的 `PenguinGoMagpie.data\PenguinGoMagpie.settings.json`。升级时把新版 EXE 放回原目录，即可继续使用已保存的账号。

在账号页点击“刷新余额”，确认模型清单可用，再启动本地代理。将“本地代理”页的 Base URL 填到 Magpie 的自定义供应商，协议选择 OpenAI 兼容；API Key 留空即可。代理仅监听本机回环地址。

关闭浏览器页面不会停止服务。右键托盘图标可重新打开管理页面或退出；页面底部也提供“退出后台程序”。退出程序会停止代理。

## 保留的功能

- 多 API Key 账号管理、启停与自动保存。
- 读取 API Key 接口实际返回的通用余额与可用模型；可在应用内管理多个独立网页登录账号，分别读取 Gemini 专用额度、签到状态并手动签到。
- 同一模型按可用余额权重选择账号；余额为零的账号跳过。余额不可用时轮询。
- 本机回环地址上的 OpenAI `/v1/models` 和 `/v1/chat/completions` 接口，支持文本、图片 URL、函数工具、流式响应与用量统计。
- 程序目录 DPAPI 加密配置和 Windows 系统托盘后台运行。

网页登录使用应用打开的隔离 Edge/Chrome 临时配置；每个网页账号单独保存 `go.penguin.ooo` 会话 Cookie，并使用 Windows DPAPI 加密。登录成功后列表 ID 和显示名称使用 Penguin Go 返回的账号用户名，不要求手动取别名；已存在的用户名会阻止重复加入。后台每 5 分钟调用官网只读余额和签到状态接口，绝不自动签到；点击“检查”后，右下角会显示检查进度和结果。点击“一键签到”会并行为已登录且明确未签到的账号签到，右下角汇总新签到、已签到、跳过及失败数量。若官网在响应中轮换 Cookie，会自动加密更新。此心跳能减少会话闲置，但不能覆盖 Penguin Go 的服务端过期策略，固定过期时间尚未公开。退出应用会关闭临时登录窗口并清理临时浏览器配置；会话失效后可单独重新登录。Cookie 不会展示在 UI、状态 API 或日志中。代理不要求本地 API Key，仅绑定在 `127.0.0.1`，所以 Magpie 可只填 URL。代理不在失败后自动重试，以免重复扣费。当前不支持 Responses API、图像或语音生成、向量嵌入和 OpenAI 专有推理格式。

## 开发与构建

需要 Windows 和 Python 3.11；Node.js 只用于运行预览脚本。

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
npm test
powershell -ExecutionPolicy Bypass -File .\build-browser.ps1
```

构建产物为 `release-browser/PenguinGo-Magpie-2.2.5-portable.exe`。发布只需这个 EXE；不需要单独携带 Node.js、Python、Electron、Qt 或额外的运行时文件。管理界面使用电脑现有的默认浏览器。配置里的密钥和网页会话由 Windows DPAPI 按当前用户加密；把 EXE 给其他人后，对方应添加自己的账号，不能直接解密你的配置。
