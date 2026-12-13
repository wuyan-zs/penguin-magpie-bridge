<p align="center">
  <img src="src/renderer/penguin-mark.svg" width="64" height="64" alt="">
</p>

<h1 align="center">Penguin Go → Magpie</h1>

<p align="center">把 Penguin Go 的模型接入 Magpie，在 Windows 上管理多个账号的余额与签到。</p>

<p align="center">
  <strong><a href="https://github.com/wuyan-zs/penguin-magpie-bridge/releases/download/v2.2.5/PenguinGo-Magpie-2.2.5-portable.exe">下载 Windows x64 单文件版（v2.2.5）</a></strong>
  &nbsp;·&nbsp; <a href="https://github.com/wuyan-zs/penguin-magpie-bridge/releases/latest">最新发布</a>
  &nbsp;·&nbsp; <a href="LICENSE">MIT 许可证</a>
</p>

![本地代理页，右上角可启动代理，Base URL 右侧可复制地址](docs/images/local-proxy.png)

## 接入 Magpie

1. 把下载的 EXE 放进可写的文件夹，双击打开管理页。
2. 在 **账号** 页点击 **添加 API Key**，填入账号名称和 Penguin Go API Key，再点击 **验证并添加**。在 **模型** 页可查看模型 ID 和来源账号。
3. 在 **代理** 页点击 **启动代理**。状态变为 **已运行** 后，复制 **Base URL**。
4. 在 Magpie 的 **供应商** 页打开 **自定义供应商**，按下表填写。点击 **获取模型**，再点击 **添加**。

| Magpie 字段 | 填写内容 |
| --- | --- |
| 名称 | 自定，例如 `Penguin Go` |
| 协议 | **OpenAI 兼容** |
| Base URL | 粘贴第 3 步复制的地址，默认是 `http://127.0.0.1:38765/v1` |
| API 密钥 | **留空**。Penguin Go 的 API Key 由本机桥接程序保存。 |

## 查看额度与一键签到

在 **账号** 页点击 **添加网页登录账号**，按提示在独立的 Chrome 或 Edge 窗口登录。列表会显示 Penguin Go 返回的账号名。要添加另一个账号，再点一次同一按钮。

- **检查** 会更新该账号的 Gemini 专用额度、通用余额和今日签到状态。多个账号可以点 **全部检查**。
- **一键签到** 会同时处理已登录且尚未签到的账号。右下角汇总新签到、已签到、跳过和失败的数量，并显示失败原因。

程序每 5 分钟读取一次网页账号状态。签到由你手动触发。官网更新 Cookie 时，程序会保存新会话。会话过期后，可对该账号点击 **重新登录**。

## 后台运行与升级

关闭管理页后，已启动的代理会继续运行。右键系统托盘里的企鹅图标，可选择 **打开管理界面** 或 **关闭代理并退出**。

账号配置自动保存在 EXE 旁的 `PenguinGoMagpie.data\PenguinGoMagpie.settings.json`。程序使用当前 Windows 用户的 DPAPI 加密 API Key 和网页登录 Cookie。升级时从托盘退出旧版，再将新版 EXE 放到原目录启动，即可沿用账号。分享给他人时，只需发送 EXE。

## 开发参考

<details>
<summary>本地接口与多账号路由</summary>

桥接程序只监听 `127.0.0.1`，将 OpenAI Chat Completions 请求转换为 Penguin Go 的 MMSP 请求。

| 请求 | 用途 |
| --- | --- |
| `GET /v1/models` | 列出已启用账号提供的模型 |
| `POST /v1/chat/completions` | 支持文本、图片 URL、函数工具、流式回复和用量统计 |

在 **账号** 页点 **刷新余额**，可重新读取已启用 API Key 账号的通用余额和模型。同一模型有多个来源时，代理优先按通用余额加权分配请求。如果没有已知正余额，就在余额未知的账号间轮询。代理会跳过余额为零的账号，每个聊天请求只转发一次。

当前兼容范围限于上表中的模型列表和聊天接口。Responses API、图像或语音生成、向量嵌入和 OpenAI 专有推理格式均超出这一范围。

</details>

<details>
<summary>从源码测试和构建 Windows 单文件版</summary>

在 Windows 上安装 Python 3.11，然后在项目根目录运行以下 PowerShell 命令。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest test.test_bridge test.test_browser_backend
powershell -ExecutionPolicy Bypass -File .\build-browser.ps1
```

构建的 EXE 位于 `release-browser` 目录。安装了 Node.js 的开发者也可以运行 `npm run preview`，用独立的空配置预览管理页。

</details>
