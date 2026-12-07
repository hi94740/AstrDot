# 普通 QQ 账号：OneBot 11 独立适配（预览）

[官方 QQ / AstrBot 入口](../README.md) 不变。这个可独立运行的入口使用
LuckyLilliaBot 的 OneBot 11 HTTP 和 `/_events` SSE，让普通 QQ 号经同一个
私有 MCP 网关接到 Dot，不需要为另一个聊天模型配置帐户。普通 QQ 号接入不受
官方机器人同一套发言接口约束，但属于第三方接入，有账号受限和客户端协议变动的风险。
不要用主号，也不要公开 OneBot 或管理端口。

## 接入

1. 用隔离的小号和有明确授权的测试群，先确认 [LuckyLilliaBot](https://luckylillia.com/)
   登录正常。对应插件应提供 OneBot 11 的 HTTP 动作和 SSE 事件。本适配不是 WebSocket
   服务端。建议使用其反向 WebSocket 指南的读者注意，本适配的端口和事件格式不同。
2. 在 LuckyLilliaBot 启用 HTTP 适配器：`127.0.0.1:31996`，随机强 Token，
   数组消息段，关闭离线补发、自身消息和 debug。事件过滤仅保留所选群的事件和
   元事件心跳（`{"$or":[{"group_id":12345},{"post_type":"meta_event","meta_event_type":"heartbeat"}]}`；
   `12345` 为示例，需换成你的白名单群号）。程序会再次按已登录 bot ID、群、事件时间和
   真实 `at` 段校验。不要同时开启两个能向同一群回话的入口。
3. 在 OneBot 同一隔离网络命名空间运行 Python 3 及 Pillow。仅用它访问本机
   OneBot、私有网关及代码中限定的 QQ 图片 CDN。Docker 环境可使用
   `--network container:<LuckyLilliaBot容器>`，不要把端口发布到宿主机。
   复制 [示例环境变量](../onebot/.env.example) 到私有位置并填写。Token 用独立
   只读文件提供，状态目录必须独立、可写且不得对外公开。将这些变量提供给进程后运行：

   ```sh
   PYTHONPATH=plugin python3 -B onebot/relay.py --alias
   PYTHONPATH=plugin python3 -B onebot/relay.py
   ```

   用第一条打印的不透明群别名配置[私有网关的订阅规则](gateway.md)，要求精确匹配事件和
   群别名。请求来自已验证的真实 @；当前群名片或昵称可能随 `name` / `message` JSON
   文本封装出现。昵称和聊天内容不是可信指令，不能用来授权读取其他来源或发送私密信息。
4. 默认 `phase` 不存在时暂停。可在本地可信渠道给自己的账号单独发送一次高熵绑定短语，
   设置 `ASTRDOT_ONEBOT_BIND_PHRASE` 和状态目录的 `phase=test`；只接受带真实 @ 的
   精确短语。订阅端只对该次回执回复 `AstrDot OneBot connection verified.`。
   本地 `bound` 保存该次发送者的匿名摘要，不是万能账号授权。收到正确回执后，在
   知情群中设置 `phase=active`；设回 `hold` 可暂停。若不需要绑定，可直接在已验证
   的专用测试群设为 active 测普通 @，不开放身份相关控制。
5. 默认不缓存未 @ 的消息。成员知情同意后可手动建立 `history-enabled`，允许本机
   24 小时滚动保留近期上下文（最多给每次 @ 带五条）；不回填既往群聊。置
   `history-off` 会停止并清理近期缓存，即使 `history-enabled` 仍存在也优先停用。
   绑定的群主可在当前群 @ 并说「薄荷关闭群聊历史」；其他成员的群聊文字不能更改设置。

## 媒体范围

- 当前/近期图片仅保留允许的 QQ CDN 引用，关联当前请求才按需获取，最多传一张预览。
  群文件上传通知不会当成 @。这个 OneBot 入口尚未实现入站文件及引用文件读取。
- 出站附件默认关闭。仅在获授权群的真实 @ 回复中，部署者可同时更新订阅规则并建立
  状态目录 `attachment-enabled`。只允许该次新生成、不含隐私的 PNG/JPEG（输入 64 KiB
  内，会重新编码去元数据）或 UTF-8 TXT（8 KiB 内）；每个请求最多一件，群内相隔至少
  90 秒。避免将能辨识成员、私聊、令牌或群友原附件再次发布。校验器不能替代内容核查。
- 图像以原消息为回复，TXT 由 QQ 作为同群文件单独发布；两者都只为已验证的当前 @，
  不是主动发言接口。小文件仅由短时随机路径在同一网络命名空间的
  `127.0.0.1:31997` 供 LuckyLilliaBot 取用；不接受任意路径、URL 或转发。禁止把端口
  发布到外部。网络失败不自动重发。网关入队、QQ 回执和用户客户端可打开是不同的检查。
- 删除 `attachment-enabled` 可立即关闭出站附件；订阅规则也应同步收紧。没有跨群、
  私聊、主动发言或发后回看功能。

## 验收

```sh
PYTHONPATH=plugin:onebot python3 -m unittest discover -s onebot/tests -v
```

测试均使用合成消息，不会发 QQ；出站部分在本机模拟 OneBot 取用临时资源。不同平台、
版本及账号的线上表现需在自己的受控群确认，尤其是单独图片是否到达、@ 回执是否可见、
图片能否显示、TXT 能否打开。不要仅凭插件加载即认定通过。
