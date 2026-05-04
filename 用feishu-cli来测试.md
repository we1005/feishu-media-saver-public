# 用 lark-cli 发消息测试 bot

本文记录如何通过 lark-cli 在命令行里向 Media-downloader bot 发消息，实现端到端自动化测试，无需手动打开飞书 App。

---

## 前提条件

| 依赖 | 安装方式 |
|---|---|
| lark-cli | `npx @larksuite/cli@latest install` |
| Python 3.13 SSL 证书 | `/Applications/Python\ 3.13/Install\ Certificates.command`（只需一次） |

---

## 一次性配置

### 1. 配置 lark-cli（首次）

```bash
lark-cli config init   # 选择现有应用或新建，填入 App ID / App Secret
```

### 2. 用户授权（首次）

lark-cli 需要以你的用户身份发消息，需要授权两个 scope：

```bash
lark-cli auth login --scope "im:message.send_as_user"
# 命令会阻塞并输出一个 URL，在浏览器里打开完成授权
```

验证授权状态：

```bash
lark-cli auth status
# tokenStatus 应为 "valid"，scope 里应包含 im:message.send_as_user
```

### 3. 获取 bot 与你的 P2P chat_id（首次）

lark-cli 和 Media-downloader bot 是不同的应用，open_id 是 app 隔离的，不能直接互用。
解决方法：用 bot 的 `tenant_access_token` 向你发一条消息，借此建立/找到 P2P 会话并拿到 `chat_id`。

```bash
# 1. 获取 bot 的 tenant_access_token
BOT_APP_ID="cli_xxxxxxxxxxxx"
BOT_APP_SECRET="<bot .env 里的 FEISHU_APP_SECRET>"
TOKEN=$(curl -s -X POST "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal" \
  -H "Content-Type: application/json" \
  -d "{\"app_id\":\"$BOT_APP_ID\",\"app_secret\":\"$BOT_APP_SECRET\"}" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['tenant_access_token'])")

# 2. 获取你的 union_id（从 lark-cli auth status 里的 userOpenId 推导，
#    或直接运行下面的命令）
MY_UNION_ID=$(lark-cli api GET /open-apis/authen/v1/user_info --as user \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['data']['union_id'])")

# 3. 用 bot token 以 union_id 向你发一条消息，建立 P2P 会话，拿到 chat_id
CHAT_ID=$(curl -s -X POST \
  "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=union_id" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"receive_id\":\"$MY_UNION_ID\",\"msg_type\":\"text\",\"content\":\"{\\\"text\\\":\\\"bot ready\\\"}\"}" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['data']['chat_id'])")

echo "CHAT_ID=$CHAT_ID"
```

记下 `CHAT_ID`（格式 `oc_xxx`），之后每次测试直接用。

把它存成环境变量供后续步骤使用即可。

---

## 日常测试流程

### 1. 启动 bot

```bash
cd /Users/admin/Desktop/personal/feishu-media-saver
uv run --project bot python -m bot.main > /tmp/feishu-bot.log 2>&1 &
# 等 3-5 秒，确认连上飞书 websocket
grep "connected to wss" /tmp/feishu-bot.log
```

### 2. 发测试消息

```bash
CHAT_ID="oc_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"

lark-cli im +messages-send \
  --as user \
  --chat-id "$CHAT_ID" \
  --text "<在这里粘贴分享文本>"
```

常用测试链接（从 `test_downloads.py` 里取）：

```bash
# 抖音视频
lark-cli im +messages-send --as user --chat-id "$CHAT_ID" \
  --text "7.43 复制打开抖音，看看【子柒的作品】# 重金属摇滚  [#重金属摇滚 - 抖音](https://v.douyin.com/TQ46dSo3AIw/)"

# 抖音图文
lark-cli im +messages-send --as user --chat-id "$CHAT_ID" \
  --text "5.15 复制打开抖音，看看【菲大爷.💋的图文作品】[#热门 #我和我的猫 - 抖音](https://v.douyin.com/yxWloicA5nI/)"

# 小红书视频
lark-cli im +messages-send --as user --chat-id "$CHAT_ID" \
  --text "亢奋新一季将加一个新角色💜 http://xhslink.com/o/5joItH0J7St"

# 微博
lark-cli im +messages-send --as user --chat-id "$CHAT_ID" \
  --text "https://weibo.com/6163077792/5290960627960336"
```

### 3. 查看 bot 日志

```bash
tail -f /tmp/feishu-bot.log
```

期望看到的日志序列：
```
recv chat_id=oc_xxx text='...'
httpx: HTTP Request: GET https://v.douyin.com/...
httpx: HTTP Request: GET https://www.iesdouyin.com/share/video/.../
httpx: HTTP Request: GET https://aweme.snssdk.com/aweme/v1/playwm/...
bot: uploaded: video xxxxx.mp4 (5.4MB)
```

### 4. 验证 bot 是否发回消息

```bash
lark-cli api GET "/open-apis/im/v1/messages" \
  --as user \
  --params "{\"container_id_type\":\"chat\",\"container_id\":\"$CHAT_ID\",\"page_size\":5,\"sort_type\":\"ByCreateTimeDesc\"}" \
  | python3 -c "
import sys, json
d = json.loads(sys.stdin.read())
for m in d.get('data',{}).get('items',[]):
    sender = m.get('sender',{}).get('id','?')
    mtype = m.get('msg_type','')
    body = str(m.get('body',{}).get('content',''))[:100]
    ct = m.get('create_time','')
    print(f'{ct} [{sender}] {mtype}: {body}')
"
```

正常的回复序列（bot 的 app_id = `cli_xxxxxxxxxxxx`）：
```
... [cli_xxxxxxxxxxxx] text: {"text":"✅ 完成，共 1 个文件。"}
... [cli_xxxxxxxxxxxx] media: ...     ← 视频/图片
... [cli_xxxxxxxxxxxx] text: {"text":"⏳ 正在下载 (dy) ..."}
... [ou_xxx]               text: {"text":"<你发的链接>"}
```

### 5. 停止 bot

```bash
pkill -f "bot.main"
```

---

## 故障排查

| 现象 | 原因 | 修复 |
|---|---|---|
| `SSL: CERTIFICATE_VERIFY_FAILED` | Python 框架版 SSL 证书未安装 | 运行 `/Applications/Python\ 3.13/Install\ Certificates.command` |
| `open_id cross app` | 跨 app 使用 open_id | 用 `chat_id` 代替（见上方第 3 步） |
| `missing_scope: im:message.send_as_user` | lark-cli 缺授权 | `lark-cli auth login --scope "im:message.send_as_user"` |
| `tokenStatus: needs_refresh` | access token 过期但 refresh token 有效 | lark-cli 会自动刷新，直接使用即可 |
| bot 收到消息但无输出 | bot 未运行或未连上 websocket | 检查 log 里有无 `connected to wss://` |
