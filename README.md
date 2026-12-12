# Penguin Go → Magpie 轻量桥接

Windows 单文件工具，把 Penguin Go MMSP 接口转换成 Magpie 可用的 OpenAI Chat Completions 服务。界面使用系统浏览器显示，关闭页面后程序保留在系统托盘。

## 使用

运行 `release-browser/PenguinGo-Magpie-2.1.3-portable.exe`，程序会打开本地管理页面。添加 Penguin Go API Key 后会自动保存在 EXE 同目录的 `PenguinGoMagpie.data\PenguinGoMagpie.settings.json`，并由 Windows DPAPI 加密。放在旧版 EXE 所在目录时，旧的 `PenguinGoMagpie.data` 配置可以继续读取。

选择“读取模型与余额”，确认模型清单可用，再启动本地代理。将“本地代理”页的 Base URL 填到 Magpie 的自定义供应商，协议选择 OpenAI 兼容；API Key 留空即可。代理仅监听本机回环地址。

关闭浏览器页面不会停止服务。右键托盘图标可重新打开管理页面或退出；页面底部也提供“退出后台程序”。退出程序会停止代理。

## 保留的功能

- 多 API Key 账号管理、启停与自动保存。
- 读取 API Key 接口实际返回的通用余额与可用模型。
- 同一模型按可用余额权重选择账号；余额为零的账号跳过。余额不可用时轮询。
- 本机回环地址上的 OpenAI `/v1/models` 和 `/v1/chat/completions` 接口，支持文本、图片 URL、函数工具、流式响应与用量统计。
- 程序目录 DPAPI 加密配置和 Windows 系统托盘后台运行。

网页登录、每日签到和接口没有稳定提供的专用额度已移除。代理不要求本地 API Key，仅绑定在 `127.0.0.1`，所以 Magpie 可只填 URL。代理不在失败后自动重试，以免重复扣费。当前不支持 Responses API、图像或语音生成、向量嵌入和 OpenAI 专有推理格式。

## 开发与构建

需要 Windows 和 Python 3.11；Node.js 只用于运行预览脚本。

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
npm test
powershell -ExecutionPolicy Bypass -File .\build-browser.ps1
```

构建产物为 `release-browser/PenguinGo-Magpie-2.1.3-portable.exe`。发布只需这个 EXE；不需要单独携带 Node.js、Python、Electron、Qt 或额外的运行时文件。管理界面使用电脑现有的默认浏览器。配置里的密钥由 Windows DPAPI 按当前用户加密；把 EXE 给其他人后，对方应添加自己的 API Key，不能直接解密你的账号配置。
