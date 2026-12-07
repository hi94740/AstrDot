# AstrDot

把聊天平台接到**已有的 ChatGPT Dot**。首个适配为普通 QQ 群里的官方 QQ 机器人，AstrBot 负责消息收发，Dot 通过私有 MCP Events 订阅被唤醒。AstrDot 不是模型代理、不需要另外配置 LLM 提供商，也不注册第三方 Agent Runner。

```text
QQ 官方 WebSocket → AstrBot 插件 → 私有 HTTPS 网关 → MCP Events → Dot
QQ 原群 ← 带原消息 ID 的被动回复 ← AstrBot 轮询 ← 网关 ← Dot 回执工具
```

- 只有白名单群的真正 @ 才唤醒。默认不缓存普通群消息。经群主同意并告知成员后，可开启最近 24 小时滚动缓存，只在当前 @ 提到上下文时附带同群最近几条。不会向 QQ 拉取旧记录或补抓漏收的消息。默认拒绝所有群。
- 群号、成员与原消息 ID 留在 AstrBot，网关只接收不透明 ID、提问及有限的同群文本。事件只含请求编号。网关不会让聊天内容作为系统指令。
- 回复只能关联到原请求、原群和原消息 ID；过期或失败不会自动变成主动推送。QQ 的主动发言权限与限额另测，本版无任意群发送工具。
- QQ 推送的其他机器人消息可进入上下文，真正 @ 才可能唤醒；可识别的机器人共用 90 秒唤醒限频，仍忽略自身消息。腾讯是否推送官方机器人之间的消息，需要在对应群里实测。
- 默认只做文本，附件可选开启。未实现跨群检索、私聊、群管理或使用聊天内容触发外部操作。

普通 QQ 小号也可使用 [LuckyLilliaBot / OneBot 11 独立入口（预览）](docs/onebot.md)，不修改下文的官方机器人部署。

## 独立运行

1. 准备支持 Docker Compose 的宿主机。此仓库使用 AstrBot v4.30.3，管理页仅绑定宿主机的 `127.0.0.1:16185`。复制 `.env.example` 到 `.env`，设置权限 600，未配置时不启用桥接。
2. 将 `plugin/` 下的 `main.py`、`core.py`、`media.py` 和 `metadata.yaml` 复制到 `data/plugins/astrbot_plugin_astrdot/`，运行 `docker compose up -d`。通过宿主机本地浏览器首次登录并修改管理密码。不要公开管理页或容器日志。
3. 在 AstrBot 中使用 [QQ 官方 WebSocket 适配器](https://docs.astrbot.app/platform/qqofficial/websockets.html)。仅接入群主明确允许的群。要使用近期上下文，先告知成员，再在手机 QQ 群设置开启「获取群内全部消息」，并设置 `ASTRDOT_HISTORY_ENABLED=1`。设回 `0` 并重启容器可停止普通消息缓存并清理既有上下文。平台 ID 用 AstrBot 配置中的适配器 ID；群 OpenID 可在测试事件对应的本地 `/sid` 中核对。致密权限场景下限制允许触发的发送者。
4. [部署私有 MCP 网关](docs/gateway.md)，将网关 URL 和两类对应凭据写入本机 `.env`，用 `docker compose up -d` 更新专用容器。在 Dot 私聊中连接私有插件并明确授权订阅。在独立实例关闭 AstrBot 自带的对话模型（`provider_settings.enable=false`）、内置指令和追踪，以免原生 AI 同时回复或报找不到提供商。桥接请求使用明确的 `AstrDot/0.1.0` 客户端标识。
5. 验收：默认普通群消息不缓存也不唤醒；开启上下文后普通消息仅进入本地短期缓存。真实 @ 并发出问题，应只唤醒一次，回复只回到原群。确认 @ 别人、@全体、其他群、重复事件以及晚到回复不会发送消息。主动发言如需支持，先在同一测试群里单独核对 QQ 权限。

## 群内身份与称呼

网关向订阅者提供按群隔离的稳定匿名发送者标识，不包含原始 QQ OpenID。可以通过部署者自己的可信流程核对群主身份，但不要将昵称、群消息甚至已核对的群内身份当作私有操作授权。仅保留成员本人主动提供的称呼。本仓库不含线上绑定、群配置或个人数据，也不包含特定部署的配对流程。

## 测试

```sh
PYTHONPATH=plugin python3 -m unittest discover -s plugin/tests -v
node --test gateway/test.mjs  # Node 24+
```

测试使用模拟消息和内存 SQLite。QQ 实机接入还需自己的机器人、群主授权和实测。

## 许可证

[GNU Affero General Public License v3.0](LICENSE)，与 AstrBot v4.30.3 一致。

## 可选附件支持

默认关闭。群友知情后，可按 [私有网关说明](docs/gateway.md#optional-small-attachments-default-off)
开启 @ 消息及明确引用中的图片和小文件；可分别开启近期图片和文件链接历史（最多 24 小时）。
普通图片和文件都不唤醒，也不后台下载；明确 @ 提问时才取对应的近期附件。
不回填旧聊天，不扩展主动发言或跨群发送。
