# AstrDot

把聊天平台接到**已有的 ChatGPT Dot**。首个适配为普通 QQ 群里的官方 QQ 机器人，AstrBot 负责消息收发，Dot 通过私有 MCP Events 订阅被唤醒。AstrDot 不是模型代理、不需要另外配置 LLM 提供商，也不注册第三方 Agent Runner。

```text
QQ 官方 WebSocket → AstrBot 插件 → 私有 HTTPS 网关 → MCP Events → Dot
QQ 原群 ← 带原消息 ID 的被动回复 ← AstrBot 轮询 ← 网关 ← Dot 回执工具
```

- 只有白名单群的真正 @ 才唤醒。普通文本仅作短期本地上下文；不轮询 QQ 历史、不会回填机器人加入前或断线错过的消息。默认拒绝所有群。
- 群号、成员与原消息 ID 留在 AstrBot，网关只接收不透明 ID、提问及有限的同群文本。事件只含请求编号。网关不会让聊天内容作为系统指令。
- 回复只能关联到原请求、原群和原消息 ID；过期或失败不会自动变成主动推送。QQ 的主动发言权限与限额另测，本版无任意群发送工具。
- 第一版只做文本。未实现跨群检索、私聊、附件、群管理或使用聊天内容触发外部操作。

## 独立运行

1. 准备支持 Docker Compose 的宿主机。此仓库使用 AstrBot v4.30.3，管理页仅绑定宿主机的 `127.0.0.1:16185`。复制 `.env.example` 到 `.env`，设置权限 600，未配置时不启用桥接。
2. 将 `plugin/` 下的 `main.py`、`core.py` 和 `metadata.yaml` 复制到 `data/plugins/astrbot_plugin_astrdot/`，运行 `docker compose up -d`。通过宿主机本地浏览器首次登录并修改管理密码。不要公开管理页或容器日志。
3. 在 AstrBot 中使用 [QQ 官方 WebSocket 适配器](https://docs.astrbot.app/platform/qqofficial/websockets.html)。仅接入群主明确允许、成员已被告知的测试群，开启「获取群内全部消息」。平台 ID 用 AstrBot 配置中的适配器 ID；群 OpenID 可在测试事件对应的本地 `/sid` 中核对。致密权限场景下限制允许触发的发送者。
4. [部署私有 MCP 网关](docs/gateway.md)，将网关 URL 和两类对应凭据写入本机 `.env`，用 `docker compose up -d` 更新专用容器。在 Dot 私聊中连接私有插件并明确授权订阅。关闭 AstrBot 对该实例不必要的追踪、历史记录及其他 AI/自动回复功能。
5. 验收：普通群消息进入本地上下文、不唤醒；接着真实 @ 发出问题，应只唤醒一次并回到同一群。确认 @ 别人、@全体、其他群、重复事件以及晚到回复不会发送消息。主动发言如需支持，先在同一测试群里单独核对 QQ 权限。

## 测试

```sh
PYTHONPATH=plugin python3 -m unittest discover -s plugin/tests -v
node --test gateway/test.mjs  # Node 24+
```

测试使用模拟消息和内存 SQLite。QQ 实机接入还需自己的机器人、群主授权和实测。

## 许可证

[GNU Affero General Public License v3.0](LICENSE)，与 AstrBot v4.30.3 一致。
