# XianyuAutoAgent-WebUI

面向闲鱼卖家的 AI 客服助手。通过浏览器管理闲鱼账号、商品资料和回复话术，让 AI 接待已录入商品的咨询。遇到需要自己沟通的买家，可以按会话暂停自动回复。

[下载最新版本](https://github.com/Mark990903/XianyuAutoAgent-WebUI/releases/latest) · [反馈问题](https://github.com/Mark990903/XianyuAutoAgent-WebUI/issues)

## 主要功能

- **AI 客服与议价**：根据买家消息、商品资料和聊天历史，选择默认客服、议价或技术咨询话术。议价次数会提供给模型作为对话进度参考。
- **商品资料**：按闲鱼链接或商品 ID 保存标题、售价、成色、发货方式等资料。可以尝试读取单个商品，也可以手动录入。通过 WebUI 启动的机器人只自动回复已录入商品的咨询。
- **话术编辑与沙盒**：编辑意图分类、默认客服、议价和技术咨询提示词，在沙盒里模拟买家提问。沙盒回复只显示在页面上。
- **人工接管**：在对应的闲鱼会话里发送配置的切换词（默认是 `。`），暂停该会话的机器人回复。再次发送可恢复。
- **运行管理**：在控制台启停机器人、看实时日志、导出诊断信息，并在历史会话中查看聊天和议价次数。桌面版支持托盘驻留和程序内更新。

## 下载与首次使用

从 [GitHub Releases](https://github.com/Mark990903/XianyuAutoAgent-WebUI/releases/latest) 下载对应压缩包，完整解压后启动。

| 系统 | 压缩包 | 启动方式 |
| --- | --- | --- |
| Windows x64 | `XianyuAutoAgent-Windows-x64.zip` | 双击 `XianyuAutoAgent.exe` |
| macOS Apple 芯片 | `XianyuAutoAgent-macOS-arm64.zip` | 双击「启动闲鱼助手.app」 |

程序启动后会打开浏览器管理页，默认地址是 [http://127.0.0.1:8080](http://127.0.0.1:8080)。请保留程序旁的 `_internal` 目录。

1. 打开「账号与模型」，选择模型预设或填写 OpenAI 兼容接口地址、模型名和 API 密钥。
2. 点击「扫码一键获取 Cookie」，在程序打开的 Chrome 或 Edge 窗口中用闲鱼 App 扫码。登录后页面会自动填入 Cookie，也可以手动填写。点「测试连接」分别查看闲鱼和模型的连通情况，再保存配置。
3. 打开「我的商品」，录入希望交给 AI 接待的商品。可先用「专家与沙盒」模拟常见问题，检查话术和报价是否符合预期。
4. 返回「运行控制台」，如果机器人尚未运行，点击「启动机器人」。关闭管理页后，桌面程序会继续运行。要彻底退出，请使用页面或托盘里的「退出软件」。

## 从源码运行

发行构建使用 Python 3.10。安装依赖后，从仓库根目录启动 WebUI。

```bash
git clone https://github.com/Mark990903/XianyuAutoAgent-WebUI.git
cd XianyuAutoAgent-WebUI
python -m pip install -r requirements.txt -r web_ui/requirements-ui.txt
python web_ui/launcher.py
```

首次启动会创建运行所需的配置和目录，可在管理页完成账号与模型配置。使用 `--port 8081` 可更换端口，使用 `--no-browser` 可关闭自动打开浏览器。

### Docker Compose

在仓库根目录将 `.env.example` 复制为 `.env`，再启动 WebUI 服务。

```bash
docker compose -f docker-compose.web.yml up -d --build
```

浏览器访问 [http://localhost:8080](http://localhost:8080)。容器部署请在「账号与模型」手动填写 Cookie。Compose 会将 `.env`、`prompts/` 和 `data/` 挂载到容器中。

## 本地数据与更新

| 路径 | 内容 |
| --- | --- |
| `.env` | 闲鱼 Cookie、模型 API 密钥和运行设置 |
| `prompts/` | 可编辑的客服提示词 |
| `data/chat_history.db` | 商品资料、聊天记录和议价次数 |

桌面版的数据位于程序目录，源码版位于仓库根目录。迁移时可一并备份以上内容。Cookie 和 API 密钥请留在本机配置中。

桌面版通过 GitHub Release 检查和下载更新，安装包需要能被程序访问。源码版和 Docker 版使用各自的代码或镜像更新方式。

## 来源与许可

本项目基于 [shaxiu/XianyuAutoAgent](https://github.com/shaxiu/XianyuAutoAgent) 的闲鱼客服实现，增加了 Web 管理界面、桌面发行包和部署入口。感谢上游作者及 [cv-cat/XianYuApis](https://github.com/cv-cat/XianYuApis) 项目的贡献。

许可证见 [GNU GPL v3](LICENSE)。
